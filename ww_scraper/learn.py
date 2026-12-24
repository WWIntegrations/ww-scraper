"""Learn where a value lives on a page from example values, and read it on other pages.

No selectors to write and no model to call. learn() takes a few pages with the values a
person read off them and returns a recipe: plain JSON that lists, per field, every
independent way that led to the right value on the examples. extract() follows all of them
on a new page and compares the answers.

Ways are grouped into families, because two class names on one element are one piece of
evidence, not two:

    data      JSON-LD, microdata, og:/product:/article: meta
    name      class, id, itemprop, rel and test attributes, alone or inside a named ancestor
    label     the text in front of the value ("Price:", a <dt>, a <th>)
    heading   the page's only h1
    title     the <title> around a fixed prefix or suffix
    place     the position in the document (weak: it may confirm a value, never give one)

A value is returned when the families agree, or when at least two agree against one. One
against one is a tie, and a tie is null with the reason. So is a page that does not look like
the examples. A wrong value in a dataset looks like a right one; a null does not.
"""
from __future__ import annotations

import bisect
import re

from .address import absolute
from .extract import MAX_JSONLD_BLOCKS, Node, build_tree, microdata
from .stopping import pause

RECIPE_VERSION = 1
STRONG = ("data", "name", "label", "heading", "title")
FAMILY = {"jsonld": "data", "microdata": "data", "meta": "data", "name": "name", "label": "label",
          "heading": "heading", "title": "title", "place": "place"}
MAX_FIELDS = 40
MAX_EXAMPLES = 10
MAX_NODES = 60_000             # a page with more elements, or more text once every element's own
MAX_PAGE_TEXT = 32_000_000     # text is counted, gives nulls with the reason
MAX_HITS = 500                 # a name on more elements than this says nothing about one value
MAX_CANDIDATES = 20_000        # looked at per field and example; a page of a shop has up to 8,000
MAX_LOCATORS = 12              # kept per family and field
MAX_VALUE = 2000
MAX_TEXT = 2 * MAX_VALUE       # an element with more text holds no value, only elements that do
MAX_AFFIX = 40

_WS = re.compile(r"\s+")
_SKIP = {"script", "style", "noscript", "template", "svg", "head"}
_STRUCK = {"del", "s", "strike"}
_INLINE = {"a", "abbr", "b", "bdi", "bdo", "cite", "code", "data", "del", "em", "font", "i", "ins", "kbd", "mark",
           "q", "s", "small", "span", "strike", "strong", "sub", "sup", "time", "u", "var", "wbr"}
_NAME_ATTRS = ("itemprop", "id", "class", "rel", "data-testid", "data-test", "data-qa")
_READS = ("content", "datetime", "href", "src", "title", "alt", "value")
# Two characters that no text may hold (Unicode noncharacters; icon fonts use the private ones):
_SUP = "\ufdd0"                # stands for the start of a <sup>, so 49<sup>99</sup> is not 4999
_DOT = "\ufdd1"                # stands for a dot that is the decimal mark beyond doubt (_exact)
_LONG = "\u2026" * (MAX_TEXT + 1)       # stands for every text over MAX_TEXT; fits no shape


class LearnError(ValueError):
    """The examples do not lead to a usable recipe; .problems lists why, per field."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


# --- text and numbers -------------------------------------------------------------------------

def _raw_text(node: Node) -> str:
    """Text of an element: block elements are set apart, struck-out text and scripts left out.
    View.raw() gives the same per element, from the texts of its children."""
    parts, stack = [], [node]
    while stack:
        n = stack.pop()
        if isinstance(n, str):
            parts.append(n)
            continue
        if n is not node and (n.tag in _SKIP or n.tag in _STRUCK):
            parts.append(" ")
            continue
        block = n.tag not in _INLINE
        if n.tag == "sup":
            parts.append(_SUP)
        if block:
            parts.append(" ")
            stack.append(" ")
        stack.extend(reversed(n.children))
    return "".join(parts)


def _tidy(text: str) -> str:
    return _WS.sub(" ", text.replace(_SUP, "").replace(_DOT, ".")).strip()


def _exact(text: str) -> str:
    """A value that is written for programs, in JSON or in an attribute: the dot of 3.129 is its decimal mark there,
    whatever the page does in the text people see."""
    return text.replace(".", _DOT) if re.fullmatch(r"-?\d+\.\d+", text) else text


_NUM = re.compile(r"(?<![\w.,])[-\u2212]?\d(?:[\d.,'\u2019 \u00a0\u202f]*\d)?")
_CURRENCY = re.compile(r"[$\u20ac\u00a3\u00a5\u20b9\u20ba\u20bd\u20b4]|z\u0142|K\u010d|\bkr\b|\bFt\b|\blei\b|\b[A-Z]{3}\b")


def parse_number(text: str, decimal: str = None):
    """The one number in text as a float, or None when there is none, more than one, or it can
    be read two ways ("1.234" is 1234 or 1.234). decimal: the separator the examples used."""
    exact, text = _DOT in text, text.replace(_DOT, ".")
    text = re.sub(rf"(\d)\s*{_SUP}\s*(\d\d)(?!\d)", r"\1.\2", text).replace(_SUP, "")
    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2019", "'").strip()
    if len(text) > 40:
        return None
    found = _NUM.findall(re.sub(r"(?<=[A-Z\u0142$\u20ac\u00a3])(?=\d)", " ", text))
    if len(found) != 1:
        return None
    s = found[0].replace("\u2212", "-")
    sign, s = (-1, s[1:]) if s.startswith("-") else (1, s)
    seps = [c for c in s if not c.isdigit()]
    if not seps:
        return float(sign * int(s)) if len(s) <= 15 else None
    last = seps[-1]
    head, tail = s.rsplit(last, 1)
    groups = re.split(r"[.,' ]", head)
    if last in ".," and seps.count(last) == 1 and len(tail) != 3:
        is_decimal = True
    elif last in ".," and seps.count(last) == 1 and len(set(seps)) > 1:
        is_decimal = True                              # 1 234.567: the last, different one
    elif last in ".," and seps.count(last) == 1:       # 1.234
        if head == "0" or exact:
            is_decimal = True
        elif decimal is None or decimal == last:
            return None
        else:
            is_decimal = False
    else:
        is_decimal = False
    if not is_decimal:
        groups, tail = groups + [tail], ""
    if len(groups) > 1 and not (1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:])):
        return None                                    # "12 05 2026", "49 99": not one number
    digits = "".join(groups)
    if not digits or len(digits) > 15:
        return None
    return sign * float(f"{digits}.{tail or 0}")


def _decimal_of(text: str):
    """The decimal separator a number text shows beyond doubt, or None."""
    m = re.search(r"([.,])\d{1,2}(?!\d)", text)
    return m.group(1) if m and parse_number(text) is not None else None


def _pattern(value: str) -> str:
    return re.sub(r"[^\W\d_]+", "a", re.sub(r"\d+", "0", value))


_DATEISH = {"0 a 0", "a 0, 0", "0. a 0"}


class Shape:
    """What a value of the field has to look like, taken from the examples."""

    def __init__(self, kind="text", patterns=(), longest=0, decimal=None):
        self.kind, self.patterns, self.longest, self.decimal = kind, list(patterns), longest, decimal
        self._seen: dict = {}

    @classmethod
    def of(cls, values):
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            return cls("number")
        texts = [str(v) for v in values]
        if all(_CURRENCY.search(t) and parse_number(t, _decimal_of(t)) is not None for t in texts):
            return cls("money", longest=max(map(len, texts)),
                       decimal=next((d for d in map(_decimal_of, texts) if d), None))
        pats = {_pattern(t) for t in texts}
        strict = len(pats) == 1 and all("0" in p and (" " not in p or "a" not in p or p in _DATEISH) for p in pats)
        return cls("code" if strict else "text", sorted(pats) if strict else [], max(map(len, texts)))

    @property
    def numeric(self):
        return self.kind in ("number", "money")

    def fits(self, text: str) -> bool:
        if not text or len(text) > MAX_VALUE:
            return False
        if self.numeric:
            return parse_number(text, self.decimal) is not None
        if self.kind == "code":
            return _pattern(text) in self.patterns and len(text) <= 2 * self.longest + 4
        return len(text) <= 4 * self.longest + 60 and any(c.isalnum() for c in text)

    def key(self, text: str):
        """Two texts with the same key are the same value."""
        if self.numeric:
            n = parse_number(text, self.decimal)
            return None if n is None else round(n, 6)
        return _tidy(text).casefold()

    def value(self, text: str, before: str = "", after: str = "", cut: str = ""):
        """(key, text) of the value in a text of a page, None when there is none. Hundreds of names lead to one text."""
        asked = text, before, after, cut
        if asked not in self._seen:
            text = _cut(text[:10] if cut == "date" else text, before, after)
            text = None if text is None else _plain(text, self)
            self._seen[asked] = (self.key(text), text) if text is not None and self.fits(text) else None
        return self._seen[asked]

    def to_dict(self):
        d = {"kind": self.kind, "longest": self.longest}
        if self.patterns:
            d["patterns"] = self.patterns
        if self.decimal:
            d["decimal"] = self.decimal
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(d["kind"], d.get("patterns", ()), int(d.get("longest", 0)), d.get("decimal"))


# --- a page, indexed once ---------------------------------------------------------------------

def _stable(token: str) -> bool:
    return 0 < len(token) <= 60 and len(re.findall(r"\d", token)) < 4


def names_of(node: Node) -> list:
    out = []
    for attr in _NAME_ATTRS:
        value = node.attrs.get(attr)
        if value:
            out += [f"{attr}={t}" for t in value.split()[:12] if _stable(t)]
    return out


class View:
    """The parts of a page the locators look at. Pages are hostile until shown otherwise: every
    step here is linear in the page, whatever the nesting, and what it keeps is bounded."""

    def __init__(self, html: str, url: str = ""):
        from .extract import _load_jsonld
        self.url = url
        self.root = build_tree(html or "")
        self.nodes, self.named, self.tags, self.meta, self.title, self.h1 = [], {}, {}, {}, "", []
        self.struck: set = set()       # id() of every element inside <del>, <s> or <strike>
        self._texts: dict = {}
        self._kept = 0                 # characters in _texts
        self._reads: dict = {}         # (id(element), attribute) -> what it says
        self._free: dict = {}          # name or tag -> (elements with it that are not struck out, their positions)
        self._around: dict = {}        # id(parent) -> {id(child): (text before it, next sibling)}
        self._labels = None
        self._areas: dict = {}         # name -> [(first, last)] positions covered by elements with it
        self._spot: dict = {}          # id(element) -> position in document order
        self.jsonld, blocks, walked, html_names = [], 0, [], []
        stack = [self.root]
        while stack and len(self.nodes) < MAX_NODES:
            n = stack.pop()
            if not len(walked) % 2000:
                pause()
            self._spot[id(n)] = len(walked)
            walked.append(n)
            if n.tag in _STRUCK or id(n.parent) in self.struck:
                self.struck.add(id(n))
            if n.tag == "title" and not self.title and n.parent is not None and n.parent.tag != "svg":
                self.title = _tidy(n.text())[:MAX_TEXT]
            elif n.tag == "meta":
                key = (n.attrs.get("property") or n.attrs.get("name") or "").lower()
                if key.startswith(("og:", "product:", "article:", "author", "description")):
                    self.meta.setdefault(key, _exact(_tidy(n.attrs.get("content", ""))[:MAX_TEXT]))
            elif n.tag == "script" and (n.attrs.get("type") or "").lower() == "application/ld+json":
                blocks += 1
                if blocks <= MAX_JSONLD_BLOCKS:
                    self.jsonld += _load_jsonld(n.text())
            elif n.tag == "html":
                html_names = names_of(n)
            if n.tag in _SKIP and n.tag != "head":
                continue
            if n.tag not in ("#root", "html", "head", "title", "meta", "link", "base") or "itemprop" in n.attrs:
                self.nodes.append(n)
                self.tags.setdefault(n.tag, []).append(n)
                for name in names_of(n):
                    self.named.setdefault(name, []).append(n)
                if n.tag == "h1":
                    self.h1.append(n)
            stack.extend(c for c in reversed(n.children) if isinstance(c, Node))
        self.too_large = bool(stack)
        self._last = last = list(range(len(walked)))     # position of each element's last descendant
        for i in range(len(walked) - 1, 0, -1):
            up = self._spot[id(walked[i].parent)]
            if last[up] < last[i]:
                last[up] = last[i]
        self._areas.update((name, [(0, len(walked))]) for name in html_names)
        self.data = {}
        for kind, items in (("jsonld", self.jsonld), ("microdata", microdata(self.root, url, _exact))):
            _flatten(items, kind, self.data)

    def raw(self, node) -> str:
        """The text of an element, put together from the texts of its children (_raw_text)."""
        known = self._texts.get(id(node))
        if known is None:
            block, size = node.tag not in _INLINE, 0
            parts = ([_SUP] if node.tag == "sup" else []) + ([" "] if block else [])
            for c in node.children:
                text = (_WS.sub(" ", c) if isinstance(c, str) else
                        " " if c.tag in _SKIP or c.tag in _STRUCK else self.raw(c))
                size += len(text)
                if size > MAX_TEXT:
                    known = _LONG
                    break
                parts.append(text)
            else:
                known = "".join(parts + [" "] if block else parts)
                self._kept += len(known)
                if self._kept > MAX_PAGE_TEXT:
                    self.too_large, known = True, _LONG
            self._texts[id(node)] = known
        return known

    def _inside(self, name) -> list:
        """[(first, last)]: the positions that lie inside an element with this name."""
        areas = self._areas.get(name)
        if areas is None:
            areas, end = [], -1
            for n in self.named.get(name, ()):
                first = self._spot[id(n)]
                if first > end:                         # not inside the one before
                    end = self._last[first]
                    areas.append((first, end))
            self._areas[name] = areas
        return areas

    def found(self, loc: dict) -> list:
        """The elements a name or a tag leads to, in document order, without those in struck-out text. None at all when
        it leads to more than MAX_HITS."""
        own = "name" if "name" in loc else "tag"
        if (own, loc[own]) not in self._free:
            nodes = (self.named if own == "name" else self.tags).get(loc[own], ())
            nodes = [n for n in nodes if id(n) not in self.struck]
            self._free[own, loc[own]] = nodes, [self._spot[id(n)] for n in nodes]
        nodes, spots = self._free[own, loc[own]]
        if "within" not in loc:
            return nodes if len(nodes) <= MAX_HITS else []
        out, areas = [], self._inside(loc["within"])
        for first, last in areas if len(areas) <= 10 * MAX_HITS else ():
            at = bisect.bisect_right(spots, first)
            end = bisect.bisect_right(spots, last, at)
            if len(out) + end - at > MAX_HITS:
                return []
            out += nodes[at:end]
        return out

    def around(self, node) -> tuple:
        """(nearest text before the node in its parent, next sibling with text or None)."""
        parent = node.parent
        if parent is None:
            return "", None
        known = self._around.get(id(parent))
        if known is None:
            known, text, last = {}, "", None
            for c in parent.children:
                is_node = isinstance(c, Node)
                own = c if not is_node else (
                    "" if c.tag in _SKIP or c.tag in _STRUCK else self.raw(c))
                if is_node:
                    known[id(c)] = [text, None]
                if own.strip():
                    if last is not None:
                        known[id(last)][1] = c
                    text, last = own, (c if is_node else None)
            self._around[id(parent)] = known
        return tuple(known.get(id(node), ("", None)))

    def read(self, node, how="text") -> str:
        if how == "text":
            return self.raw(node)
        if (id(node), how) not in self._reads:
            value = node.attrs.get(how, "")
            if len(value) > MAX_TEXT:
                value = _LONG
            elif how in ("href", "src"):
                value = absolute(self.url, value)
            elif how in ("content", "value"):
                value = _exact(value)
            self._reads[id(node), how] = value
        return self._reads[id(node), how]


def _flatten(items, kind, out, limit=5000):
    """{(kind, type, "offers.price"): [values]} of JSON-LD-shaped items; lists add no index."""
    count = 0
    stack = [(i, None, ()) for i in reversed(items)]
    while stack and count < limit:
        obj, typ, path = stack.pop()
        count += 1
        if isinstance(obj, list):
            stack.extend((o, typ, path) for o in reversed(obj[:200]))
        elif isinstance(obj, dict):
            t = obj.get("@type")
            t = t[0] if isinstance(t, list) and t else t
            if typ is None:
                typ = t if isinstance(t, str) else ""
                if "@graph" in obj:
                    stack.append((obj["@graph"], None, ()))
            if len(path) < 6:
                stack.extend((v, typ, path + (str(k),)) for k, v in reversed(list(obj.items())[:200])
                             if not str(k).startswith("@"))
        elif isinstance(obj, (str, int, float)) and not isinstance(obj, bool) and path:
            text = _WS.sub(" ", str(obj)).strip()[:MAX_VALUE]
            out.setdefault((kind, typ, ".".join(path)), []).append(_exact(text) if kind == "jsonld" else text)


# --- locators ---------------------------------------------------------------------------------

def _label_text(text: str) -> str:
    text = _tidy(text).rstrip(":\uff1a ").casefold()
    return text if 0 < len(text) <= 40 and any(c.isalpha() for c in text) else ""


def _before(node: Node, view: View) -> str:
    """The label in front of a node: the nearest text before it, looking up to three levels up."""
    for _ in range(3):
        text = view.around(node)[0]
        if text:
            return _label_text(text) if len(text) < 400 else ""
        node = node.parent
        if node is None:
            break
    return ""


def _path(node: Node) -> str:
    """main/p[2]/span[1]: the position below the nearest landmark."""
    parts = []
    while node.parent is not None and node.tag not in ("main", "body", "#root"):
        same = [c for c in node.parent.children if isinstance(c, Node) and c.tag == node.tag]
        parts.append(f"{node.tag}[{next(i for i, c in enumerate(same, 1) if c is node)}]")
        node = node.parent
    return "/".join([node.tag, *reversed(parts)])


def _at_path(path: str, view: View) -> list:
    first, *steps = path.split("/")
    nodes = view.tags.get(first, [])
    for step in steps:
        m = re.fullmatch(r"([a-z][a-z0-9:-]*)\[(\d{1,5})\]", step)
        if not m:
            return []
        below = []
        for n in nodes:
            same = (c for c in n.children if isinstance(c, Node) and c.tag == m.group(1))
            below += [c for i, c in enumerate(same, 1) if i == int(m.group(2))]
        nodes = below
    return nodes


def _cut(text: str, before: str, after: str):
    """text without the fixed words around the value, or None when they are not there."""
    if not before and not after:
        return text
    plain = _tidy(text)
    if len(plain) <= len(before) + len(after) or not plain.startswith(before) or not plain.endswith(after):
        return None
    return plain[len(before):len(plain) - len(after)].strip()


def _nodes(loc: dict, view: View, shape: Shape) -> list:
    kind = loc["kind"]
    if kind == "name":
        return view.found(loc)
    if kind == "heading":
        return view.h1 if len(view.h1) == 1 else []
    if kind == "place":
        return _at_path(loc["path"], view)
    if kind == "label":
        return _labelled(loc["label"], view, shape)
    return []


def _labelled(label: str, view: View, shape: Shape) -> list:
    """Elements right behind the label. When a second value of the same shape follows at once
    (old price, new price) both are returned, which makes the label undecided."""
    if view._labels is None:
        view._labels = {}
        for n in view.nodes:
            if id(n) not in view.struck and view.raw(n).strip():
                view._labels.setdefault(_before(n, view), []).append(n)
    hits = view._labels.get(label, ())
    out = []
    for n in hits if len(hits) <= MAX_HITS else ():
        out.append(n)
        after = view.around(n)[1] if shape.kind != "text" else None
        if isinstance(after, Node) and shape.fits(_plain(view.raw(after), shape)):
            out.append(after)
    return out


def _plain(text: str, shape: Shape) -> str:
    """Text for shape and comparison: numbers keep the <sup> mark, the rest is tidied."""
    return _WS.sub(" ", text).strip() if shape.numeric else _tidy(text)


def _texts_at(loc: dict, view: View, shape: Shape):
    kind = loc["kind"]
    if kind in ("jsonld", "microdata"):
        return view.data.get((kind, loc["type"], loc["path"]), [])
    if kind == "meta":
        return [view.meta[loc["name"]]] if view.meta.get(loc["name"]) else []
    if kind == "title":
        return [view.title]
    return (view.read(n, loc.get("read", "text")) for n in _nodes(loc, view, shape))


def values_at(loc: dict, view: View, shape: Shape) -> dict:
    """{key: text} of the distinct fitting values the locator leads to. Two are as good as more:
    only a locator that leads to one value says anything."""
    out, around = {}, (loc.get("before", ""), loc.get("after", ""), loc.get("cut", ""))
    for text in _texts_at(loc, view, shape):
        got = shape.value(text, *around)
        if got:
            out.setdefault(*got)
            if len(out) > 1:
                break
    return out


# --- learning ---------------------------------------------------------------------------------

def _affixes(text: str, value: str, shape: Shape):
    """{} when text is the value, {"before", "after"} when fixed words surround it, else None."""
    if shape.numeric:
        return {} if shape.fits(text) and shape.key(text) == shape.key(value) else None
    plain = _tidy(text)
    if plain.casefold() == _tidy(value).casefold():
        return {}
    i = plain.find(_tidy(value))
    if i < 0:
        return None
    before, after = plain[:i], plain[i + len(_tidy(value)):]
    if len(before) > MAX_AFFIX or len(after) > MAX_AFFIX or re.search(r"\d", before + after):
        return None
    if (before and before[-1].isalnum()) or (after and after[0].isalnum()):
        return None                                    # part of a longer word
    return {k: v for k, v in (("before", before), ("after", after)) if v}


def _candidates(view: View, value: str, shape: Shape) -> dict:
    """Every way to the value on this page, each under a key of its own."""
    out = {}

    def add(**loc):
        if len(out) < MAX_CANDIDATES:
            out.setdefault(tuple(sorted(loc.items())), loc)

    for (kind, typ, path), texts in view.data.items():
        for text in texts:
            if _affixes(text, value, shape) == {}:
                add(kind=kind, type=typ, path=path)
            elif re.fullmatch(r"\d{4}-\d\d-\d\d", value) and text.startswith(value + "T"):
                add(kind=kind, type=typ, path=path, cut="date")
    for name, text in view.meta.items():
        fix = _affixes(text, value, shape)
        if fix is not None:
            add(kind="meta", name=name, **fix)
    if view.title and not shape.numeric:
        fix = _affixes(view.title, value, shape)
        if fix is not None:
            add(kind="title", **fix)
    hits = []
    for at, n in enumerate(view.nodes):
        if not at % 2000:
            pause()
        reads = ["text"] + [a for a in _READS if n.attrs.get(a)]
        for how in reads:
            text = view.read(n, how)
            if len(text) <= len(value) + 400:
                fix = _affixes(text, value, shape)
                if fix is not None:
                    hits.append((n, how, fix))
    for n, how, fix in hits[:200]:
        extra = dict(fix, **({} if how == "text" else {"read": how}))
        for name in names_of(n):
            add(kind="name", name=name, **extra)
        up, depth = n.parent, 0
        while up is not None and depth < 5 and len(out) < MAX_CANDIDATES:
            for within in names_of(up):
                for name in names_of(n):
                    add(kind="name", name=name, within=within, **extra)
                add(kind="name", tag=n.tag, within=within, **extra)
            up, depth = up.parent, depth + 1
        if how == "text":
            label = _before(n, view)
            if label and label != _tidy(value).casefold():
                add(kind="label", label=label, **fix)
            if n.tag == "h1":
                add(kind="heading", **fix)
        add(kind="place", path=_path(n), **extra)
    return out


def _robust(loc: dict):
    """Sort key: simpler locators first."""
    return (bool(loc.get("before") or loc.get("after")), "within" in loc, "tag" in loc, len(str(loc)))


def learn(examples) -> dict:
    """examples: [(url, html, {field: value or None})]. A value is what a person sees on the
    page; None says the page does not have the field. Returns the recipe; raises LearnError."""
    if not examples or len(examples) > MAX_EXAMPLES:
        raise LearnError([f"give 1 to {MAX_EXAMPLES} example pages"])
    views = [View(html, url) for url, html, _ in examples]
    if any(v.too_large for v in views):
        raise LearnError([f"{v.url or 'an example page'}: {_TOO_LARGE}" for v in views if v.too_large])
    fields = list(dict.fromkeys(f for _, _, values in examples for f in values))
    if not fields or len(fields) > MAX_FIELDS:
        raise LearnError([f"give 1 to {MAX_FIELDS} fields"])
    recipe = {"recipe": RECIPE_VERSION, "examples": len(examples), "fields": {}}
    problems = []
    for name in fields:
        known = [(v, ex[2].get(name)) for v, ex in zip(views, examples) if name in ex[2]]
        given = [(v, value) for v, value in known if value is not None and str(value).strip()]
        if not given:
            problems.append(f"{name}: no example has a value")
            continue
        if len({isinstance(value, str) for _, value in given}) > 1:
            problems.append(f"{name}: some examples are numbers and some are text")
            continue
        shape = Shape.of([value for _, value in given])
        texts = [(v, _as_text(value)) for v, value in given]
        need = 1 if len(texts) == 1 else max(2, (len(texts) + 1) // 2)
        ways, good = {}, {family: [] for family in (*STRONG, "place")}
        for view, value in texts:
            for key, loc in _candidates(view, value, shape).items():
                ways.setdefault(key, loc)
        for loc in sorted(ways.values(), key=_robust):
            pause()
            mine = good[FAMILY[loc["kind"]]]
            if len(mine) < MAX_LOCATORS and _right(loc, known, shape, need):
                mine.append(loc)
        kept = [loc for mine in good.values() for loc in mine]
        if shape.numeric and shape.decimal is None:
            shape.decimal = _style_of(kept, texts, shape)
        if not any(FAMILY[loc["kind"]] != "place" for loc in kept):
            problems.append(f"{name}: {_why_not(texts, shape, kept)}")
            continue
        recipe["fields"][name] = {"shape": shape.to_dict(), "locators": kept}
    if problems:
        raise LearnError(problems)
    recipe["types"] = sorted(set.intersection(*[{k[1] for k in v.data if k[1]} for v in views]))
    return recipe


def _as_text(value) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return _exact(format(value, "f").rstrip("0").rstrip(".")) if isinstance(value, float) else str(value)


def _right(loc, known, shape, need) -> bool:
    """The locator gives the example's value wherever it gives one, and does so often enough."""
    hits = 0
    for view, value in known:
        got = values_at(loc, view, shape)
        if value is None:
            if len(got) == 1:
                return False
        elif len(got) == 1:
            if next(iter(got)) != _number_key(value, shape):
                return False
            hits += 1
    return hits >= need


def _number_key(value, shape):
    return round(float(value), 6) if isinstance(value, (int, float)) else shape.key(value)


def _style_of(locs, texts, shape):
    for loc in locs:
        if loc["kind"] in ("name", "label"):
            for view, _ in texts:
                for text in values_at(loc, view, shape).values():
                    if _decimal_of(text):
                        return _decimal_of(text)
    return None


def _why_not(texts, shape, kept) -> str:
    if kept:
        return "only its position on the page could be learned; add a second example page"
    for view, value in texts:
        if not _is_on(view, value, shape):
            return (f"the value {value.replace(_DOT, '.')[:60]!r} is not on {view.url or 'the example page'}; "
                    'a page that scripts fill in has to be rendered ("render": true)')
    return "no place gives the example value on every example page; check the values, copied as shown"


def _is_on(view, value, shape) -> bool:
    """Does the value stand anywhere on the page: in its text, its data or its <meta>?"""
    said = [_raw_text(view.root), view.title, *view.meta.values(), *(t for texts in view.data.values() for t in texts)]
    if not shape.numeric:
        return any(value.casefold() in _tidy(text).casefold() for text in said)
    want = _number_key(value, shape)
    numbers = {n for text in said for found in _NUM.findall(text.replace(_DOT, ".")) for n in (found, *found.split())}
    return any(parse_number(n, mark) == want for n in numbers for mark in ".,")


# --- extraction -------------------------------------------------------------------------------

_TOO_LARGE = f"the page is too large to read as a whole (over {MAX_NODES:,} elements, or as much text)"


def _vote(spec, shape, view):
    """{family: (key, text, locator)} of the families that point at exactly one value."""
    votes = {}
    split = set()
    for loc in spec["locators"]:
        family = FAMILY[loc["kind"]]
        got = values_at(loc, view, shape)
        if len(got) != 1 or family in split:
            continue
        key, text = next(iter(got.items()))
        if family in votes and votes[family][0] != key:
            split.add(family)                          # the family contradicts itself: no vote
            del votes[family]
        elif family not in votes:
            votes[family] = (key, text, loc)
    return votes


def _reworded(title: str, value: str) -> bool:
    """Does one part of a page title ("Name | slogan | shop") name the same thing in other
    words: at least half of its words, and two of them, are in the value?"""
    words = set(re.findall(r"\w+", value.casefold()))
    for part in re.split(r"\s[|\u2013\u2014\u2022:-]\s", title.casefold()):
        own = set(re.findall(r"\w+", part))
        common = len(own & words)
        if common >= 2 and common * 2 >= len(own):
            return True
    return False


def _settle(votes: dict, min_signals: int, text: bool = False):
    """(winning key or None, reason). Strong families decide; place only confirms."""
    strong = {}
    for family, (key, _, _) in votes.items():
        if family != "place":
            strong.setdefault(key, []).append(family)
    if text and "title" in votes and strong[votes["title"][0]] == ["title"]:
        # <title> is written for search engines: another wording of what the page itself says
        # neither confirms nor contradicts it. A title about something else still does.
        if any(_reworded(votes["title"][1], v[1]) for f, v in votes.items() if f not in ("title", "place")):
            del strong[votes["title"][0]]
    if not strong:
        return None, "not found"
    ranked = sorted(strong.items(), key=lambda kv: -len(kv[1]))
    best, families = ranked[0]
    against = sum(len(f) for _, f in ranked[1:])
    if against and (against > 1 or len(families) < 2):
        said = "; ".join(f"{'+'.join(f)} says {next(votes[x][1] for x in f)!r}"[:120] for _, f in ranked[:3])
        return None, "signals disagree: " + _tidy(said)
    if len(families) < min_signals:
        return None, f"only {'+'.join(families)} found it, {min_signals} signals asked for"
    return best, ""


def _alone(key, votes: dict, spec: dict, shape: Shape, view: View) -> str:
    """Why the one family that found the value is not enough, or "". The price of a related product carries the class
    name of a price too: on a product without a price it is the only one there, at another place than the examples had."""
    found = [family for family, vote in votes.items() if vote[0] == key]
    if len(found) != 1 or found == ["data"]:
        return ""
    by_family = {}
    for loc in spec["locators"]:
        by_family.setdefault(FAMILY[loc["kind"]], []).append(loc)
    silent = {family for family, locs in by_family.items()
              if not any(_tidy(text) for loc in locs for text in _texts_at(loc, view, shape))}
    here = f"only {found[0]} found it, at another place than in the examples"
    if "data" in silent and {key[:2] for key in view.data} & {
            (loc["kind"], loc["type"]) for loc in by_family["data"] if "type" in loc}:
        return here + ", and the data of the page does not have it"
    if found == ["name"] and "label" in silent:
        return here + " and without its label"
    return ""


def extract(recipe: dict, html: str, url: str = "", min_signals: int = 1) -> dict:
    """{"fields": {name: value or None}, "issues": {name: reason}, "evidence": {name: {...}}}"""
    view = View(html, url)
    fields, issues, evidence = {}, {}, {}
    for name, spec in recipe["fields"].items():
        shape = Shape.from_dict(spec["shape"])
        votes = _vote(spec, shape, view)
        key, why = _settle(votes, min_signals, shape.kind == "text")
        fields[name] = None
        if key is not None and (why := _alone(key, votes, spec, shape, view)):
            key = None
        if key is None:
            issues[name] = why
            continue
        agree = [f for f, v in votes.items() if v[0] == key]
        shown = [f for f in ("label", "name", "heading", "title", "data") if f in agree]
        text = votes[shown[0]][1]
        fields[name] = _value(key, text, shape)
        evidence[name] = {"signals": agree, "text": _tidy(text)[:200], "locator": votes[shown[0]][2]}
        others = [f for f, v in votes.items() if v[0] != key]
        if others:
            evidence[name]["disagreed"] = others
    found = sum(v is not None for v in fields.values())
    total = len(fields)
    lost_type = recipe.get("types") and not {k[1] for k in view.data} & set(recipe["types"])
    if found and (found * 2 < total or (lost_type and total < 3 and all(
            len(e["signals"]) < 2 for e in evidence.values()))):
        why = f"the page does not look like the examples ({found} of {total} fields found)"
        for name in fields:
            if fields[name] is not None:
                fields[name], issues[name] = None, why
        evidence = {}
    if view.too_large:                                # what was not read could contradict the rest
        return {"fields": dict.fromkeys(fields), "issues": dict.fromkeys(fields, _TOO_LARGE), "evidence": {}}
    return {"fields": fields, "issues": issues, "evidence": evidence}


def _value(key, text, shape):
    if shape.kind == "number":
        return int(key) if float(key).is_integer() else key
    return re.sub(rf"\s*{_SUP}\s*", "." if shape.numeric else "", text).replace(_DOT, ".").strip()


# --- drift ------------------------------------------------------------------------------------

def holds(recipe: dict, url: str, html: str, result: dict) -> dict:
    """Which families still point at the accepted values of one page, as {field: {family: 1}}, with "page" for
    every field that has a value there. result: what extract() gave. Pages are added up for drift()."""
    view, out = View(html, url), {}
    for name, spec in recipe["fields"].items():
        value = result["fields"].get(name)
        if value is not None:
            shape = Shape.from_dict(spec["shape"])
            out[name] = {"page": 1, **{family: 1 for family, vote in _vote(spec, shape, view).items()
                                       if vote[0] == _number_key(value, shape)}}
    return out


def drift(recipe: dict, pages: int, held: dict) -> dict:
    """How the recipe holds up: per field the share of pages on which each family still points at
    the accepted value. held: what holds() gave for these pages, added up."""
    out = {}
    for name, spec in recipe["fields"].items():
        hits = held.get(name) or {}
        filled = hits.get("page", 0)
        out[name] = {"pages": pages, "filled": filled, "signals": {
            f: round(hits.get(f, 0) / filled, 3) if filled else 0.0
            for f in dict.fromkeys(FAMILY[loc["kind"]] for loc in spec["locators"])}}
    return out


def repair(recipe: dict, pages, need: int = 2):
    """A recipe learned again from pages the old one read with two agreeing signals, or None.
    It is a proposal: nothing replaces a recipe by itself."""
    good = []
    for url, html, result in pages:
        sure = {f: result["fields"][f] for f, e in result["evidence"].items()
                if len([s for s in e["signals"] if s != "place"]) >= 2 and not e.get("disagreed")}
        if len(sure) * 2 >= len(recipe["fields"]) and sure:
            good.append((url, html, sure))
    good.sort(key=lambda g: -len(g[2]))
    good = good[:MAX_EXAMPLES]
    if len(good) < need:
        return None
    try:
        fresh = learn(good)
    except LearnError as e:
        broken = {p.split(":", 1)[0] for p in e.problems}
        good = [(u, h, {k: v for k, v in s.items() if k not in broken}) for u, h, s in good]
        try:
            fresh = learn(good)
        except LearnError:
            return None
    for name, spec in recipe["fields"].items():     # what could not be learned again stays as it was
        fresh["fields"].setdefault(name, spec)
    return fresh


def check_recipe(recipe) -> list:
    """Problems with a recipe that came from outside (a file, an agent), as short lines."""
    if not isinstance(recipe, dict) or recipe.get("recipe") != RECIPE_VERSION:
        return [f"not a recipe of version {RECIPE_VERSION}"]
    fields = recipe.get("fields")
    if not isinstance(fields, dict) or not 1 <= len(fields) <= MAX_FIELDS:
        return ["fields: expected 1 to 40 fields"]
    if not isinstance(recipe.get("types", []), list):
        return ["types: expected a list"]
    wanted = {"jsonld": ("type", "path"), "microdata": ("type", "path"), "meta": ("name",), "name": (),
              "label": ("label",), "heading": (), "title": (), "place": ("path",)}
    out = []
    for name, spec in fields.items():
        if not isinstance(spec, dict) or not isinstance(spec.get("locators"), list) \
                or not 1 <= len(spec["locators"]) <= 7 * MAX_LOCATORS:
            out.append(f"{name}: no locators")
            continue
        shape = spec.get("shape")
        if not isinstance(shape, dict) or shape.get("kind") not in ("text", "code", "number", "money") \
                or not isinstance(shape.get("longest", 0), int) \
                or not isinstance(shape.get("patterns", []), list) \
                or shape.get("decimal") not in (None, ".", ","):
            out.append(f"{name}: bad shape")
        for loc in spec["locators"]:
            ok = isinstance(loc, dict) and loc.get("kind") in wanted \
                and all(isinstance(v, str) and len(v) <= 500 for v in loc.values()) \
                and all(k in loc for k in wanted[loc["kind"]]) \
                and (loc["kind"] != "name" or "name" in loc or ("tag" in loc and "within" in loc)) \
                and loc.get("read", "text") in ("text", *_READS)
            if not ok:
                out.append(f"{name}: bad locator {str(loc)[:80]}")
                break
    return out
