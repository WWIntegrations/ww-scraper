"""The element tree of a page, built the way browsers build it.

Broken HTML has one right reading: the HTML standard says which end tags count, what a start tag
closes, how formatting goes on behind the end of a block and where text between the cells of a table
lands. Readers see the result of these rules, so the text is taken from the same tree: what stands in
a hidden element in a browser stands in it here. Implied elements are not added, apart from the rows
of a table. markup.py tells the tags from the text.

A page served as XHTML follows the rules of XML instead: <div/> ends where it stands, and nothing is
implied.
"""
from __future__ import annotations

import bisect
import collections
import re

from . import late
from .markup import Markup
from .stopping import pause

VOID = frozenset("area base basefont bgsound br col embed frame hr img input keygen link meta param source track wbr".split())
# what stands in these is not text, or no browser shows it
NOT_TEXT = frozenset(("script style noscript noembed noframes template svg iframe object canvas audio video datalist "
                      "head title").split())
DROP = NOT_TEXT | frozenset("nav footer aside form button select textarea dialog".split())      # not in the Markdown
# Elements deeper than this are not nested further: their content joins the element at the limit.
# Real pages stay far below it; a hostile page nested thousands deep would otherwise exhaust
# Python's recursion limit when the text is written.
MAX_TREE_DEPTH = 160
# Steps beyond the reading itself, besides one for each character: copies of formatting elements and
# changes in the middle of the open ones. A page that needs more is not read further. Of 2,300 real
# pages none needed 5,000.
MAX_WORK = 500_000
# Copies included. It takes 300 MB to work with so many; the same pages had at most 16,000.
MAX_ELEMENTS = 500_000

_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_FORMATTING = frozenset("a b big code em font i nobr s small strike strong tt u".split())
_ENDS_P = frozenset(("address article aside blockquote center dd details dialog dir div dl dt fieldset figcaption figure "
                     "footer form h1 h2 h3 h4 h5 h6 header hgroup hr li listing main menu nav ol p plaintext pre search "
                     "section summary table ul xmp").split())
_IN_HEAD = frozenset("base basefont bgsound head html link meta noframes noscript script style template title".split())
_TABLE_PARTS = frozenset("caption col colgroup tbody td tfoot th thead tr".split())
_GROUPS = ("tbody", "thead", "tfoot")
_ROWS = frozenset(("table", "tr", *_GROUPS))            # these hold no text of their own
_IN_ROWS = _TABLE_PARTS | {"script", "style", "template", "form"}
_CELLS = ("td", "th", "caption", "template")            # these do
_BORDERS = frozenset(("applet", "marquee", "object", *_CELLS))      # formatting does not cross them
_SCOPE = _BORDERS | {"html", "table", "select"}         # an end tag does not reach through these
_PASSED = frozenset(("address", "div", "p"))            # a new <li> looks for the last one through these
_SPECIAL = (_ENDS_P - {"dialog"}) | _IN_HEAD | _TABLE_PARTS | _SCOPE | frozenset(
    "body button frameset iframe noembed select textarea".split())
_IMPLIED = frozenset("dd dt li optgroup option p rb rp rt rtc".split())        # they end with what holds them
_RUBY = frozenset(("rb", "rp", "rt", "rtc"))
# start tags that do not take up waiting formatting; the text in them does
_QUIET = (_ENDS_P - {"xmp"}) | _IN_HEAD | _TABLE_PARTS | _RUBY | frozenset("iframe noembed param source textarea track".split())
_CONTENT = frozenset(("applet area body br button dd dt embed hr iframe img input keygen li listing marquee object pre "
                      "select table textarea wbr xmp").split())                 # behind these <frameset> comes too late
_BREAKS_OUT = frozenset(("b big blockquote body br center code dd div dl dt em embed h1 h2 h3 h4 h5 h6 head hr i img li "
                         "listing menu meta nobr ol p pre ruby s small span strong strike sub sup table tt u ul var").split())
_FONT_LOOKS = frozenset(("color", "face", "size"))
# in SVG and MathML: from here on HTML again
_HTML_INSIDE = {"svg": ("foreignobject", "desc", "title"), "math": ("mi", "mo", "mn", "ms", "mtext")}
_RAW_HTML = ("noscript", "noembed", "noframes")         # markup for browsers without scripts or frames: text to others
_STANDARD = re.compile(r"""doctype\s+html\s*(?:system\s(?!.*/ibmxhtml1-).*|public\s*["']-//w3c//dtd\s(?:xhtml\s1|"""
                       r"""html\s4\.0(?:1?//|1\s(?:transitional|frameset)//.*["']http)).*)?""", re.I | re.S)
_BLANK = " \t\n\r\f"

# What an open element means to the rules, one letter each: * stops the end tag of an ordinary element,
# ! the search for the last <li>, # any end tag, | formatting; @ is <svg> or <math>, ^ a place for HTML
# inside them, h an HTML element there.
_MARKS = {tag: "*" + "!" * (tag not in _PASSED) + "#" * (tag in _SCOPE) + "|" * (tag in _BORDERS) for tag in _SPECIAL}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children = []
        self.parent = parent

    def iter(self):
        """This element and all inside it, in the order of the page."""
        stack = [self]
        while stack:
            n = stack.pop()
            yield n
            if n.children:
                stack.extend([c for c in n.children[::-1] if not isinstance(c, str)])

    def inside(self, but=NOT_TEXT):
        """The texts and elements in it, in the order of the page, without those of the kinds in `but`
        and what stands in them."""
        stack = self.children[::-1]
        while stack:
            c = stack.pop()
            if isinstance(c, str):
                yield c
            elif c.tag not in but:
                yield c
                stack.extend(reversed(c.children))

    def text(self, but=NOT_TEXT, most: int = 0) -> str:
        """most: about so many characters are enough. Without that, the text of elements nested in each other would be
        read once for each of them."""
        if not most:
            return "".join(c for c in self.inside(but) if isinstance(c, str))
        out, room = [], 2000 + 4 * most
        for c in self.inside(but):
            room -= 1
            if isinstance(c, str):
                out.append(c)
                room -= len(c.strip())
            if room <= 0:
                break
        return "".join(out)

    def find(self, pred):
        for n in self.iter():
            if pred(n):
                return n
        return None


class _TooMuch(Exception):
    """More work than any real page takes."""


class _TreeBuilder(Markup):
    """within: for the content of a <noscript>, which is text for a browser that runs scripts."""

    def __init__(self, xml=False, within=False):
        self.xml, self.within = xml, within
        self.root = Node("#root")
        # The open elements, the innermost last, each with its key and its marks. The key is the
        # tag, with a slash in front of it for elements of SVG and MathML. `open` tells for a key or
        # a mark where in the stack it stands, so that no rule has to search.
        self.stack, self.keys = [self.root], [("#root", "")]
        self.open = collections.defaultdict(list)
        # formatting elements without an end tag so far, None at each border; ids of those now open
        self.active, self.live = [], set()
        self.form, self.math = None, []                 # the elements of MathML
        self.quirks, self.typed = True, False           # typed: a doctype was there
        self.no_head = self.no_content = not within
        self.framed = self.is_html = self.late = False              # late: parts of the page come behind it
        self.work, self.most, self.made = 0, MAX_WORK, 0

    # -- the open elements ----------------------------------------------------------------------
    @property
    def cur(self):
        return self.stack[-1]

    def _at(self, *keys) -> int:
        """Where the innermost open element of these kinds is; 0 when there is none."""
        last = 0
        for key in keys:
            places = self.open.get(key)
            if places and places[-1] > last:
                last = places[-1]
        return last

    def _push(self, node, key, marks):
        if self.open["@"] and key[0] != "/":
            marks += "h"
        at = len(self.stack)
        self.stack.append(node)
        self.keys.append((key, marks))
        for k in (key, *marks):
            self.open[k].append(at)
        if key in _FORMATTING:
            self.live.add(id(node))
        elif "|" in marks:
            self.active.append(None)

    def _cut(self, at):
        """Close every element from this place on."""
        while len(self.stack) > at:
            node, (key, marks) = self.stack.pop(), self.keys.pop()
            for k in (key, *marks):
                self.open[k].pop()
            if key in _FORMATTING:
                self.live.discard(id(node))
            elif key in _CELLS:
                self._forget_inside()

    def _forget_inside(self):
        """Behind the border that was passed last, formatting begins anew."""
        while self.active and self.active.pop() is not None:
            pass

    def _pop(self):
        self._cut(len(self.stack) - 1)

    def _changed(self):
        """The stack was changed in the middle: find every place again."""
        self._spend(len(self.stack))
        self.open.clear()
        for at, (key, marks) in enumerate(self.keys):
            for k in (key, *marks):
                self.open[k].append(at)
        self.live = {id(n) for n, (key, _) in zip(self.stack, self.keys) if key in _FORMATTING}

    def _new(self, tag, attrs=None, parent=None):
        self.made += 1
        if self.made > MAX_ELEMENTS:
            raise _TooMuch
        return Node(tag, attrs, parent)

    def _spend(self, steps):
        self.work += steps
        if self.work > self.most:
            raise _TooMuch

    def _append(self, child, at=-1):
        """Put a text or an element into the open element at this place. Between the rows and cells
        of a table there is no room for it: it lands in front of the table."""
        parent, is_text = self.stack[at], isinstance(child, str)
        if self.keys[at][0] in _ROWS and not (self.xml or (not child.strip(_BLANK) if is_text else child.tag in _IN_ROWS)):
            table, template = self._at("table"), self._at("template")
            parent = self.stack[max(table, template)]
            if table > template:
                parent = parent.parent
                parent.children.insert(len(parent.children) - 1, child)         # an open table is the last child
            else:
                parent.children.append(child)
        else:
            parent.children.append(child)
        if not is_text:
            child.parent = parent

    def _in_table(self) -> bool:
        return self._at("table") > self._at(*_CELLS)

    def _foreign(self) -> int:
        """Where the <svg> or <math> begins whose rules hold here; 0 in HTML."""
        roots = self.open["@"]
        return roots[-1] if roots and roots[-1] > self._at("^") else 0

    def _leave_foreign(self):
        while self.keys[-1][0][0] == "/" and "^" not in self.keys[-1][1]:
            self._pop()

    # -- formatting: it goes on until its own end tag, over the end of the block around it ---------
    def _waiting(self, is_it) -> int:
        """Where the last such element is in the list of active formatting, back to the last border;
        -1 for none."""
        for i in range(len(self.active) - 1, -1, -1):
            if self.active[i] is None:
                break
            self.work += 1
            if is_it(self.active[i]):
                return i
        self._spend(0)
        return -1

    def _index(self, node) -> int:
        return self._waiting(lambda n: n is node)

    def _remember(self, node):
        same, before = [], self.work
        self._waiting(lambda n: n.tag == node.tag and n.attrs == node.attrs and same.append(n))
        self._spend((self.work - before) * (len(node.attrs) // 8))
        if len(same) >= 3:                              # no more than three alike
            del self.active[self._index(same[-1])]
        self.active.append(node)

    def _reopen(self):
        """<p><b>one</p>two: `two` is bold as well."""
        if not self.active or self.active[-1] is None or id(self.active[-1]) in self.live:
            return
        i = len(self.active)
        while i and self.active[i - 1] is not None and id(self.active[i - 1]) not in self.live:
            i -= 1
        for i in range(i, len(self.active)):
            old = self.active[i]
            self._spend(20 + _weight(old.attrs))        # whoever reads the tree reads the attributes of every copy
            node = self.active[i] = self._new(old.tag, old.attrs)
            self._append(node)
            self._push(node, node.tag, "")

    def _end_formatting(self, tag):
        """</b> ends its <b> even where a block inside is still open: the block goes on without it."""
        if self.keys[-1][0] == tag:
            if self.active and self.active[-1] is self.stack[-1]:       # nearly always: the last one opened ends first
                self.active.pop()
                return self._pop()
            if self._index(self.cur) < 0:
                return self._pop()
        for _ in range(8):
            i = self._waiting(lambda n: n.tag == tag)
            if i < 0:
                return self._end_ordinary(tag)
            node = self.active[i]
            if id(node) not in self.live:
                del self.active[i]
                return
            place = next(p for p in reversed(self.open[tag]) if self.stack[p] is node)
            if place < self._at("#"):
                return
            blocks = self.open["*"]
            inside = bisect.bisect_right(blocks, place)
            if inside == len(blocks):
                self._cut(place)
                del self.active[i]
                return
            self._carry_over(node, place, blocks[inside])

    def _carry_over(self, node, place, at):
        """The adoption agency algorithm of the standard: the block at `at` leaves the formatting
        element `node`, open at `place`, and takes a copy of it along for what it holds so far."""
        block, between = self.stack[at], []
        for count, n in enumerate(self.stack[at - 1:place:-1]):         # from the block outwards
            i = self._index(n)
            if i >= 0 and count < 3:
                between.append(n)
            elif i >= 0:
                del self.active[i]
        siblings = block.parent.children
        del siblings[next(i for i in range(len(siblings) - 1, -1, -1) if siblings[i] is block)]
        last, copies = block, []
        for n in between:
            self._spend(_weight(n.attrs))
            copy = self.active[self._index(n)] = self._new(n.tag, n.attrs)
            copy.children.append(last)
            last.parent = copy
            copies.append(copy)
            last = copy
        self._append(last, place - 1)
        self._spend(_weight(node.attrs))
        again = self._new(node.tag, node.attrs, block)
        again.children, block.children = block.children, [again]
        for c in again.children:
            if not isinstance(c, str):
                c.parent = again
        i = self._index(node)
        if copies:
            del self.active[i]
            self.active.insert(self._index(copies[0]) + 1, again)
        else:
            self.active[i] = again
        self.stack[place:at + 1] = [*reversed(copies), block, again]
        self.keys[place:at + 1] = [*((n.tag, self.keys[place][1]) for n in reversed(copies)), self.keys[at], self.keys[place]]
        self._changed()

    def _end_ordinary(self, tag):
        """An end tag without rules of its own does not reach through a block."""
        at = self._at(tag)
        if at > self._at("*"):
            self._cut(at)

    # -- tags -----------------------------------------------------------------------------------
    def start(self, tag, attrs, ends):
        foreign = self._foreign() if self.open["@"] and not self.xml else 0
        if foreign and (tag in _BREAKS_OUT or tag == "font" and not _FONT_LOOKS.isdisjoint(attrs)):
            self._leave_foreign()
            foreign = 0
        self.is_html = not foreign
        if self.is_html and not self.xml:
            tag = "img" if tag == "image" else tag
            if not self._make_room(tag, attrs):
                return
        node, root = self._new(tag, attrs), tag in _HTML_INSIDE and not self.xml
        if foreign:
            root = tag == self.stack[foreign].tag or tag == "svg" and self.cur.tag == "annotation-xml"
        beside = tag == "form" and not (foreign or self.xml) and self._in_table()       # it holds nothing
        self._append(node)
        if self.is_html and tag == "form":
            self.form = node
        if self.is_html and tag in VOID or beside or ends and (self.xml or foreign or root):
            return
        if self.xml:
            around, marks = self.keys[-1]
            root = tag == "math" or "m" in marks and around not in (*_HTML_INSIDE["math"], "annotation-xml")
            self._push(node, tag, "m" * root)
            self.math += [node] * root
        elif foreign or root:
            self.math += [node] * ((tag if root else self.stack[foreign].tag) == "math")
            self._push(node, "/" + tag, "@" if root else self._foreign_marks(self.stack[foreign].tag, node))
        else:
            self._push(node, tag, _MARKS.get(tag, ""))
            if tag in _FORMATTING:
                self._remember(node)

    @staticmethod
    def _foreign_marks(root, node) -> str:
        if node.tag == "annotation-xml" and root == "math":
            html = node.attrs.get("encoding", "").lower() in ("text/html", "application/xhtml+xml")
            return "*!#^" if html else "*!#"
        return "*!#^" if node.tag in _HTML_INSIDE[root] else ""

    def _make_room(self, tag, attrs) -> bool:
        """Close what this start tag ends. False: a browser ignores the tag."""
        opened, here = self.open, self.keys[-1][0]
        if tag in ("html", "body"):
            return self._outer(tag, attrs)
        if tag == "head":
            ok, self.no_head = self.no_head and here in ("#root", "html"), False
            return ok
        if self.framed or tag in ("frameset", "frame"):
            return self._frames(tag)
        if here == "head" and tag not in _IN_HEAD or here == "colgroup" and tag not in ("col", "template"):
            self._pop()
        if tag in _CONTENT and not (tag == "input" and attrs.get("type", "").lower() == "hidden"):
            self._saw_content()
        if tag in _TABLE_PARTS:
            return self._table_part(tag, here)
        if tag == "table" and self._in_table():
            self._cut(opened["table"][-1])              # a table between the cells of another
        elif tag == "li" and opened["li"] and opened["li"][-1] == opened["!"][-1]:
            self._cut(opened["li"][-1])
        elif tag in ("dd", "dt") and (at := self._at("dd", "dt")) and at == opened["!"][-1]:
            self._cut(at)
        elif tag == "form" and self.form is not None and not opened["template"]:
            return False
        if tag in _ENDS_P and opened["p"] and not (tag == "table" and self.quirks):
            if opened["p"][-1] > self._at("button", "#"):
                self._cut(opened["p"][-1])
        here = self.keys[-1][0]
        if (tag in ("select", "input", "option", "optgroup", "hr") and opened["select"]
                and opened["select"][-1] == opened["#"][-1]):
            if tag in ("select", "input"):
                self._cut(opened["select"][-1])
                if tag == "select":                     # the second one only ends the first
                    return False
            else:
                while self.keys[-1][0] in _IMPLIED and not (self.keys[-1][0] == "optgroup" and tag == "option"):
                    self._pop()
        elif tag in _HEADINGS and here in _HEADINGS or tag in ("option", "optgroup") and here == "option":
            self._pop()
        elif tag in _RUBY and self._at("ruby") > self._at("#"):
            while self.keys[-1][0] in _IMPLIED and not (self.keys[-1][0] == "rtc" and tag in ("rt", "rp")):
                self._pop()
        elif tag == "button" and opened["button"] and opened["button"][-1] > self._at("#"):
            self._cut(opened["button"][-1])
        elif tag == "nobr":
            self._reopen()
            if self._at("nobr") > self._at("#"):
                self._end_formatting("nobr")
        elif tag == "a" and (i := self._waiting(lambda n: n.tag == "a")) >= 0:
            self._forget_link(self.active[i])
        if tag not in _QUIET:
            self._reopen()
        return True

    def _table_part(self, tag, here) -> bool:
        table = self._at("table")
        if self._at("template") > table:
            return True
        if not table:
            return False
        cell = tag in ("td", "th")
        if cell or tag == "tr":
            self._cut(self._at("table", *_GROUPS, *["tr"] * cell) + 1)
            for part in ("tbody", "tr")[:1 + cell]:
                here = self.keys[-1][0]
                if here == "table" or part == "tr" and here != "tr":
                    node = self._new(part)
                    self._append(node)
                    self._push(node, part, _MARKS[part])
        elif not (tag == "col" and here == "colgroup"):
            self._cut(table + 1)
        return True

    def _forget_link(self, node):
        """Links do not nest: <a> ends the one before it, even from inside a table."""
        self._end_formatting("a")
        if (i := self._index(node)) >= 0:
            del self.active[i]
        if id(node) in self.live:
            at = next(p for p in reversed(self.open["a"]) if self.stack[p] is node)
            del self.stack[at], self.keys[at]
            self._changed()

    def _outer(self, tag, attrs) -> bool:
        """A second <html> or <body> only adds its attributes; one that comes late holds what came before."""
        if self.open["template"] or self.framed or self.within:
            return False
        if self.open[tag]:
            node = self.stack[self.open[tag][0]]
            for name, value in attrs.items():
                node.attrs.setdefault(name, value)
            return False
        if self.keys[-1][0] == "head":
            self._pop()
        base = 2 if tag == "body" and self.open["html"] else 1
        holder = self.stack[base - 1]
        node = self._new(tag, attrs, holder)
        before = [c for c in holder.children if isinstance(c, Node) and c.tag == "head" and tag == "body"]
        node.children = [c for c in holder.children if not (before and c is before[0])]
        for c in node.children:
            if not isinstance(c, str):
                c.parent = node
        holder.children = [*before[:1], node]
        self.stack.insert(base, node)
        self.keys.insert(base, (tag, _MARKS.get(tag, "")))
        self._changed()
        self.no_content = self.no_content and tag == "html"
        return False

    def _saw_content(self):
        if not self.open["template"]:
            self.no_content = False

    def _frames(self, tag) -> bool:
        """A page of frames shows no text of its own."""
        if not self.framed:
            if tag == "frame" or not self.no_content or self.open["template"]:
                return False
            self.framed = True
            self._cut(2 if self.open["html"] else 1)
            self.cur.children = [c for c in self.cur.children if isinstance(c, Node) and c.tag == "head"]
        return tag in ("frameset", "frame", "noframes")

    def end(self, tag):
        if self.xml:
            at = self._at(tag)
            return self._cut(at) if at else None
        if self.keys[-1][0][0] == "/":
            if tag in ("p", "br"):
                self._leave_foreign()
            elif (at := self._at("/" + tag)) > self._at("h"):
                return self._cut(at)
        if tag in _FORMATTING:
            return self._end_formatting(tag)
        if tag in ("html", "body") or self.framed and tag not in ("frameset", "noframes"):
            return                                      # what follows </body> still belongs to the page
        if tag == "form" and not self.open["template"]:
            return self._end_form()
        at, border = self._at(*_HEADINGS) if tag in _HEADINGS else self._at(tag), self._at("#")
        if tag == "p" and at <= self._at("button", "#") or tag == "br":
            here = self.keys[-1][0]
            if here == "head" and tag == "p":
                return
            if here in ("head", "colgroup"):            # they hold no line: it stands behind them, as text does
                self._pop()
            if tag == "br":
                self._reopen()
            return self._append(self._new(tag))         # without a start tag they still end the line
        if tag not in _SPECIAL and tag != "dialog":
            return self._end_ordinary(tag)
        if tag in _TABLE_PARTS:
            border = self._at("table", "template")
        elif tag == "table":
            border = self._at("template")
        elif tag == "template":
            border = 0
        elif tag == "li":
            border = self._at("ul", "ol", "#")
        if at and at >= border:
            self._cut(at)
            if tag in ("applet", "marquee", "object"):
                self._forget_inside()

    def _end_form(self):
        """What is still open in the form stays open, and stays in it."""
        node, self.form = self.form, None
        at = next((p for p in reversed(self.open["form"]) if self.stack[p] is node), 0)
        if not at or at < self._at("#"):
            return
        while self.keys[-1][0] in _IMPLIED:
            self._pop()
        if at == len(self.stack) - 1:
            return self._pop()
        del self.stack[at], self.keys[at]
        self._changed()

    # -- text -----------------------------------------------------------------------------------
    def is_raw(self, tag):
        """Those of SVG do hold tags, and so do all but two in XHTML."""
        if not self.is_html or self.cur.tag != tag or self.within and tag in _RAW_HTML:
            return False
        return not self.xml or tag in ("script", "style")

    def raw_text(self, tag, data):
        if tag == "plaintext":
            return self.text(data)
        if tag not in _RAW_HTML:
            return self.cur.children.append(data)
        inner = _TreeBuilder(within=True)               # a tree of its own: no tag in it closes one outside
        inner.work, inner.most, inner.made = self.work, self.most, self.made    # all of them together get no more than one
        inner.read(data)
        self.work, self.made = inner.work, inner.made
        self.cur.children = inner.root.children
        for c in self.cur.children:
            if not isinstance(c, str):
                c.parent = self.cur

    def text(self, data):
        if self.xml:
            return self.cur.children.append(data)
        here = self.keys[-1][0]
        if data[:1] == "\n" and here in ("pre", "listing") and not self.cur.children:
            data = data[1:]
        data = data.replace("\x00", "")
        if not data:
            return
        blank = not data.strip(_BLANK)
        if not blank:
            if self.framed:
                return
            self._saw_content()
            if here in ("head", "colgroup"):
                self._pop()
        if self.open["@"] and self._foreign():
            return self.cur.children.append(data)
        if not (blank and here in _ROWS):
            self._reopen()
        if self.keys[-1][0] in _ROWS:
            return self._append(data)
        self.stack[-1].children.append(data)

    def takes_cdata(self):
        return self.xml or self.keys[-1][0][0] == "/"

    def sign(self, comment):
        if self.late and comment in late.SIGNS:
            self.cur.children.append(self._new(late.SIGN, {"is": comment}, self.cur))

    def doctype(self, text):
        """The first one counts, in front of everything else."""
        if not self.typed and len(self.stack) == 1 and not any(
                isinstance(c, Node) or c.strip(_BLANK) for c in self.root.children):
            self.quirks = _STANDARD.fullmatch(text.strip()) is None
        self.typed = True

    def read(self, html):
        self.most = max(self.most, MAX_WORK + len(html))
        try:
            self.parse(html)
        except Exception:
            pass                                        # what was built until then stands

    def clear_formulas(self):
        """Take out of formulas what browsers do not draw: the notes beside them, all but the first of
        several ways to write one, phantoms, and text outside of the elements for text."""
        for n in self.math:
            if n.tag in ("annotation", "annotation-xml", "mphantom"):
                n.children = []
            elif n.tag not in (*_HTML_INSIDE["math"], "mtable", "mtr", "mtd"):
                kids = [c for c in n.children if not isinstance(c, str)]
                n.children = kids[:1] if n.tag in ("semantics", "maction") else kids


def _weight(attrs: dict) -> int:
    return sum(map(len, attrs.values())) // 4 if attrs else 0


def build_tree(html: str, xml: bool = False, flat: bool = True) -> Node:
    """xml: the page was served as XHTML. flat: no deeper than MAX_TREE_DEPTH, so that a walk by
    recursion is safe."""
    b = _TreeBuilder(xml)
    b.late = "$R" in html and late.CALL.search(html) is not None
    b.read(html)
    if b.late:
        late.put_in_place(b.root)
    b.clear_formulas()
    if flat:
        flatten(b.root)
    return b.root


_TO_A_CELL = {"tr": ("td",), **dict.fromkeys(("table", "tbody", "thead", "tfoot"), ("tr", "td"))}


def flatten(root: Node, limit: int = MAX_TREE_DEPTH) -> bool:
    """Take the elements deeper than the limit out of the tree. Their text stays, and so do elements
    without text and those left out of it. False when there was nothing to take out."""
    todo, changed, seen = [(root, 0)], False, 0
    while todo:
        n, depth = todo.pop()
        if not seen % 5000:
            pause()
        seen += 1
        if depth < limit:
            depth += 1
            todo.extend((c, depth) for c in n.children if not isinstance(c, str))
            continue
        kept, inside = [], n.children[::-1]
        for tag in _TO_A_CELL.get(n.tag, ()) if inside else ():     # a table shows what is in its cells
            n.children = [Node(tag, None, n)]
            n = n.children[0]
        while inside:
            c = inside.pop()
            if not isinstance(c, str):
                c.parent, changed = n, True
                if c.tag not in VOID and c.tag not in DROP:
                    inside.extend(reversed(c.children))
                    continue
                text, void = c.text(DROP), [v for v in c.inside(DROP) if not isinstance(v, str) and v.tag in VOID]
                for v in void:                  # in SVG and MathML such an element can hold others
                    v.children, v.parent = [], c
                c.children = [text, *void]
            kept.append(c)
        n.children = kept
    return changed
