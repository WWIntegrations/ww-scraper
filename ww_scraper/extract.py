"""HTML extraction with the standard library only.

parse_html(html, base_url) -> Page with:
  markdown   main content as Markdown (nav/footer/aside/script/style and forms dropped, unless a
             form holds the page itself; headings, paragraphs, lists, links, code, tables, quotes,
             images and formulas kept)
  title, description, canonical, lang, robots, og (dict), headings (h1-h3),
  jsonld_types, hreflang, links, images, word_count, noindex, nofollow,
  microdata  (schema.org items marked up with itemscope/itemprop, in the shape of JSON-LD)
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from . import jsontext
from .address import absolute, is_web, unusable
from .content import BLOCKS, HEADINGS, Main, WholePage, inside
from .markup import unescape
from .schema_types import type_names
from .stopping import pause
from .tree import DROP, NOT_TEXT, Node, build_tree, flatten
from .usage import robots_directives

FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/feed+json")
MAX_JSONLD_BLOCKS = 20
MAX_JSONLD_CHARS = 2_000_000        # a product with hundreds of variants takes several 100,000
MAX_JSONLD_DEPTH = 100              # lists and objects in each other; real data has about ten
MAX_CONTACT_TEXT = 5000
MAX_LENGTHENED = 2_000_000          # characters that addresses may get on top of 20 times what the page says for them
MAX_MICRODATA_ITEMS = 50
MAX_MICRODATA_PROPS = 2000          # per page, across all items
MAX_MICRODATA_VALUE = 2000          # characters per property value
MAX_MICRODATA_VALUES = 50           # values kept for one repeated property


# --- Markdown --------------------------------------------------------------------------

_WS = re.compile(r"\s+")


def _meta_name(n) -> str:
    return (n.attrs.get("name") or "").strip().lower()


def _is_robots(n) -> bool:
    return n.tag == "meta" and _meta_name(n) in ("robots", "ww-scraper")


def meta_robots(html: str) -> list:
    """The content of every robots <meta>, wherever it stands: one entry per element, since a
    directive addressed to another crawler counts to the end of its own element only."""
    return [n.attrs.get("content") or "" for n in build_tree(html or "").iter() if _is_robots(n)]


class _Addresses:
    """absolute() for one page. A page can name an address of 8,000 characters as its base, and have it in front of every
    short link: 200 KB of them would make 100 MB. Once that has gone too far, such a link has no address."""

    def __init__(self, base: str):
        self.base, self.room = base, MAX_LENGTHENED

    def __call__(self, ref) -> str:
        url = absolute(self.base, ref)
        if len(url) > 200 and (more := len(url) - 20 * (len(ref) + 10)) > 0:
            self.room -= more
            return url if self.room > 0 else ""
        return url


class _MD:
    """gone: the ids of the elements that are left out."""

    def __init__(self, base, gone=()):
        self.address, self.gone, self.in_title, self.in_cell = _Addresses(base), gone, False, False
        self.tail = ""                          # the text written last, "" where a block or a link begins
        # Lists, quotes, tables and code are put aside as lines as soon as they are written, and a mark that no page can
        # know takes their place: so no list or quote around them writes them again.
        self.parts, self.sign = [], f"\ufdd0{os.urandom(6).hex()}:"
        self.nodes = 0

    def aside(self, lines: list) -> str:
        """The mark for these lines, a paragraph of its own. A line is (what it begins with, what those begin with that
        follow when the line stands for several, its text)."""
        if not lines:
            return "\n\n"
        self.parts.append(lines)
        return f"\n\n{self.sign}{len(self.parts) - 1}\ufdd1\n\n"

    def whole(self, text: str) -> str:
        """The text with everything in its place that was put aside."""
        out, todo = [], [(text, "")]            # a text, and what the lines begin with that stand below its first one
        while todo:
            text, below = todo.pop()
            text, *marks = text.split(self.sign)
            out.append(text)
            for mark in reversed(marks):
                number, _, behind = mark.partition("\ufdd1")
                todo.append((behind, below))
                lines, deep = self.parts[int(number)], len(below) >= MAX_INDENT
                for i in range(len(lines) - 1, -1, -1):
                    first, more, line = lines[i]
                    if deep:
                        first, more = "" if first == more else first, ""
                    begin = ("\n" + below if i else "") + first
                    todo.append((begin + line if line else begin.rstrip(" "), below + more))
        return "".join(out)

    def inline(self, node, pre=False) -> str:
        out = []
        for c in node.children:
            if isinstance(c, str):
                out.append(c if pre else _WS.sub(" ", c))
                self.tail = out[-1] or self.tail
            else:
                out.append(self.node(c, inline=True))
        return "".join(out)

    def node(self, n, inline=False) -> str:
        t = n.tag
        self.nodes += 1
        if not self.nodes % 2000:
            pause()
        if t in NOT_TEXT or id(n) in self.gone:
            return ""
        if t in ("sup", "sub"):
            before = self.tail
            return _off_the_line(self.blocks(n) if not inline else self.inline(n), t, before)
        if t in BLOCKS or t in ("a", "br", "li") or t in HEADINGS:
            self.tail = ""
        if t == "span":
            twin = next((c for c in n.children if isinstance(c, Node)
                         and c.attrs.get("class", "").partition(" ")[0] in _FORMULA_TWINS), None)
            if twin is not None:
                return self.inline(twin)
        if t in HEADINGS:
            outer, self.in_title = self.in_title, True
            txt = self.inline(n).strip()
            self.in_title = outer
            return f"\n\n{'#' * int(t[1])} {txt}\n\n" if txt else ""
        if t == "br":
            return "\n"
        if t == "hr":
            return "\n\n---\n\n"
        if t == "a":
            if _marks_a_place(n):
                return ""
            txt = self.inline(n)
            href = self.address(n.attrs.get("href"))
            if n.attrs.get("href", "").startswith("#"):
                if n.attrs["href"].strip() == "#" or self.in_title or txt.lstrip().startswith("#"):
                    return txt                  # a button, or a heading that links to itself
                if _is_note(n):
                    href = "#" + href.partition("#")[2]
            if not href or href.lower().startswith(("mailto:", "tel:")) or "/cdn-cgi/l/email-protection" in href:
                return txt
            return _linked(txt, href, self.sign) if self.has_blocks(txt) else _marked(txt, "[", f"]({href})")
        if t in ("strong", "b", "em", "i"):
            txt = self.inline(n)
            mark = "**" if t in ("strong", "b") else "*"
            return _marked(txt, mark, mark) if any(map(str.isalnum, txt)) and not self.has_blocks(txt) else txt
        if t == "code":
            return _marked(self.as_written(n), "`", "`")
        if t == "img":
            src = self.address(n.attrs.get("src"))
            alt = _WS.sub(" ", n.attrs.get("alt", "")).strip()
            return f"![{alt}]({src})" if src and (alt or "alt" not in n.attrs) else ""      # alt="": it only decorates
        if t == "math":
            txt = _WS.sub(" ", self.formula(n)).strip()
            return f"\n\n{txt}\n\n" if n.attrs.get("display") == "block" and not inline else txt
        if t in ("pre", "listing", "xmp", "plaintext"):
            lang = ""
            code = n.find(lambda x: x.tag == "code")
            if code is not None:
                m = re.search(r"language-([\w+-]+)", code.attrs.get("class", ""))
                lang = m.group(1) if m else ""
            body = self.as_written(n).strip("\n")
            # code that shows a fence itself needs a longer one around it
            mark = "`" * max([3] + [len(run) + 1 for run in re.findall("`{3,}", body)])
            return self.aside([("", "", ln) for ln in (mark + lang, *body.split("\n"), mark)])
        if t in ("ul", "ol", "menu", "dir"):
            return self.list(n)
        if t == "blockquote":
            inner = _tidy(self.blocks(n))
            return self.aside([("> ", "> ", ln) for ln in inner.split("\n")] if inner else [])
        if t == "table":
            return self.table(n)
        if t in BLOCKS or t == "li":
            return "\n\n" + self.blocks(n) + "\n\n"
        return self.blocks(n) if not inline else self.inline(n)

    def has_blocks(self, txt: str) -> bool:
        """Is it more than one run of text?"""
        return "\n\n" in txt.strip() or self.sign in txt

    def as_written(self, n) -> str:
        """The text of code with its line breaks, without what is left out of a page: a "Copy" button
        is no code."""
        parts, stack = [], n.children[::-1]
        while stack:
            c = stack.pop()
            if c is None:                       # the edge of a block starts a line
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
            elif isinstance(c, str):
                if c:
                    parts.append(c)
            elif c.tag == "br":
                parts.append("\n")
            elif c.tag == "math":
                parts.append(self.formula(c))
            elif c.tag not in DROP:
                edge = [None] if c.tag in BLOCKS or c.tag == "li" else []
                stack.extend(edge + c.children[::-1] + edge)
        return "".join(parts)

    def formula(self, n) -> str:
        """MathML in one line: (a + b)/2, x^2, √(y). n: an element, or a text in a cell of a table."""
        if isinstance(n, str):
            return _WS.sub(" ", n)
        if n.tag in ("mi", "mn", "mo", "mtext", "ms"):
            return self.inline(n).translate(_UNSEEN)
        kids = _drawn(n)
        if n.tag == "mtable":
            rows = [_drawn(row) if isinstance(row, Node) and row.tag in ("mtr", "mlabeledtr") else [row] for row in kids]
            cells = ([self.formula(cell).strip() for cell in row] for row in rows)
            return "[" + "; ".join(filter(None, (", ".join(filter(None, row)) for row in cells))) + "]"
        if n.tag in _SCRIPTS and len(kids) == len(_SCRIPTS[n.tag]) + 1:
            base, *scripts = (self.formula(c).strip() for c in kids)
            return _grouped(base) + "".join(
                script if set(script) <= _MARKS else sign + _grouped(script)
                for sign, script in zip(_SCRIPTS[n.tag], scripts))
        if n.tag == "mfrac" and len(kids) == 2:
            return "/".join(_grouped(self.formula(c).strip()) for c in kids)
        if n.tag == "mroot" and len(kids) == 2:
            return f"({self.formula(kids[0]).strip()})^(1/{_grouped(self.formula(kids[1]).strip())})"
        out, apart = "", False                  # x^2 y and sin x need a space, 4ac does not
        for c in kids:
            txt = self.formula(c)
            if not txt.strip():
                continue
            if isinstance(c, str):
                out, apart = out + txt, False
                continue
            ends_apart = c.tag in _SCRIPTS or c.tag in ("mfrac", "mroot") or c.tag == "mi" and len(txt.strip()) > 1
            if c.tag == "mo" and txt.strip() in _OPERATORS:
                txt = f" {txt.strip()} " if out.strip() and out[-1] not in "([{ " else txt.strip()
            elif out[-1:].isalnum() and txt[0].isalnum() and (apart or c.tag == "mi" and ends_apart):
                txt = " " + txt
            out, apart = out + txt, ends_apart
        return f"√({out.strip()})" if n.tag == "msqrt" else out

    def blocks(self, n) -> str:
        out = []
        for c in n.children:
            if isinstance(c, str):
                out.append(_WS.sub(" ", c))
                self.tail = out[-1] or self.tail
            else:
                out.append(self.node(c))
        return "".join(out)

    def list(self, n) -> str:
        lines, loose, below = [], Node("div"), ""
        step = -1 if "reversed" in n.attrs else 1
        i = _count(n, "start", 1 if step > 0 else sum(isinstance(c, Node) and c.tag == "li" for c in n.children))
        for c in [*n.children, None]:
            if c is not None and (isinstance(c, str) or c.tag != "li"):
                loose.children.append(c)        # a text or a list between the items: a part of the one before it
                continue
            if loose.children:
                lines += [(below, below, ln) for ln in self.item(loose)]
                loose = Node("div")
            if c is not None:
                i = _count(c, "value", i)       # an item that is left out counts, as it does on the page
                if id(c) not in self.gone:
                    marker = f"{max(i, 0)}. " if n.tag == "ol" else "- "
                    below = " " * len(marker)
                    lines += [(below if at else marker, below, ln) for at, ln in enumerate(self.item(c))]
                i += step
        return self.aside(lines)

    def item(self, n) -> list:
        return [ln for ln in _tidy(self.blocks(n)).split("\n") if ln]

    def _own_rows(self, table):
        """The rows of this table, not of tables nested in its cells or its captions: walking into
        those made every level render the levels below it again (exponential time)."""
        stack = list(reversed([c for c in table.children if isinstance(c, Node)]))
        while stack:
            cur = stack.pop()
            if id(cur) in self.gone:
                continue
            if cur.tag == "tr":
                yield cur
            elif cur.tag not in ("table", "caption"):
                stack.extend(reversed([c for c in cur.children if isinstance(c, Node)]))

    def cell(self, n) -> str:
        """All that is in it, in one line. In a table within a cell nothing is set apart by "|" any more."""
        outer, self.in_cell, self.tail = self.in_cell, True, ""
        txt = _WS.sub(" ", self.whole(self.inline(n))).strip() if id(n) not in self.gone else ""
        self.in_cell = outer
        return txt if outer else txt.replace("|", "\\|")

    def table(self, n) -> str:
        rows = []
        for tr in self._own_rows(n):
            cells = [self.cell(c) for c in tr.children if isinstance(c, Node) and c.tag in ("td", "th")]
            if cells:
                rows.append(cells)
        title = "\n\n".join(_tidy(self.blocks(c)) for c in n.children
                            if isinstance(c, Node) and c.tag == "caption" and id(c) not in self.gone)
        if rows:
            # Every row gets the cells it lacks, unless that would blow the table up: one row of a thousand cells and a
            # thousand rows of one. Only the first row needs them.
            width = max(map(len, rows))
            for r in rows if width * len(rows) <= 10 * sum(map(len, rows)) else rows[:1]:
                r += [""] * (width - len(r))
            rows.insert(1, ["---"] * width)
        return "\n\n" + title + self.aside([("", "", _SPACES.sub(" ", "| " + " | ".join(r) + " |")) for r in rows])


def _marks_a_place(n) -> bool:
    """Is a link only the sign behind a heading or a paragraph, shown when the mouse is there, or the arrow
    behind a note? The mark of a note is not: 12 zł*."""
    if n.tag != "a" or not n.children or not n.attrs.get("href", "").startswith("#"):
        return False
    txt = n.text(most=4).strip()
    return 0 < len(txt) < 4 and not any(map(str.isalnum, txt)) and not set(txt) <= set("*\u2020\u2021")


def _is_note(n) -> bool:
    """Is a link to a place on the page the number of a note, as in "Koster[1]"?"""
    return (n.attrs.get("role") == "doc-noteref" or inside(n, ("sup",))
            or any(isinstance(c, Node) and c.tag == "sup" for c in n.children))


def _drawn(n) -> list:
    """What a formula shows of the parts of an element."""
    return [c for c in n.children if (c.strip() if isinstance(c, str) else c.tag not in DROP)]


ABOVE = str.maketrans("0123456789+-\u2212=()abcdefghijklmnoprstuvwxyz", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ")
BELOW = str.maketrans("0123456789+-\u2212=()", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎")
_NUMBER = re.compile(r"[-+\u2212(]?\d[\d+\u2212=().,-]*|[-+\u2212]")
_LETTERS = re.compile("[a-pr-z](?:,[a-pr-z])*")
_AFTER_A_WORD = re.compile(r"[^\W\d_]{3}$")


def _off_the_line(txt: str, tag: str, before: str) -> str:
    """Text above or below the line. Glued to what stands before it, 10<sup>6</sup> would read 106 and 19<sup>99</sup> zł
    1999 zł, so numbers get the characters that exist for them: 10⁶, 19⁹⁹, life¹. So does the letter of a note behind a
    word, Smith<sup>a</sup>. H<sub>2</sub>O and 20<sup>th</sup> read well as they are."""
    core = "".join(txt.split())
    if not core or not before or before[-1].isspace():
        return txt
    if tag == "sub":
        return core.translate(BELOW) if before[-1].isdigit() and _NUMBER.fullmatch(core) else txt
    if core in ("TM", "SM"):
        return "\u2122" if core == "TM" else "\u2120"
    if _NUMBER.fullmatch(core) or _LETTERS.fullmatch(core) and _AFTER_A_WORD.search(before):
        return core.translate(ABOVE)
    return txt


def _line(n: Node, most: int) -> str:
    """The first so many characters of an element in one line, numbers above the line as in the Markdown."""
    out, stack, room = [], n.children[::-1], 2000 + 4 * most
    while stack and room > 0:                   # what is beyond that is read for the elements around it as well
        c = stack.pop()
        room -= 1
        if not isinstance(c, str) and c.tag in ("sup", "sub"):
            c = _off_the_line(c.text(most=most), c.tag, out[-1] if out else "")
        if isinstance(c, str):
            out += [c] if c else []
            room -= len(c.strip())
        elif c.tag not in NOT_TEXT:
            stack.extend(reversed(c.children))
    return _WS.sub(" ", "".join(out)).strip()[:most]


def _marked(txt: str, before: str, after: str) -> str:
    """Marks stand at the words: the space in <b>Price: </b> goes outside, or it would be lost."""
    core = txt.strip()
    at = txt.find(core)
    return f"{txt[:at]}{before}{core}{after}{txt[at + len(core):]}" if core else txt and " "


def _count(n: Node, name: str, otherwise: int) -> int:
    """The number of an item, as an attribute says it. Markdown knows numbers of at most nine digits."""
    said = n.attrs.get(name, "").strip()
    return int(said) if _NUMERAL.fullmatch(said) else otherwise


_NUMERAL = re.compile("[0-9]{1,9}")


def _linked(txt: str, href: str, sign: str) -> str:
    """A link around several blocks, such as a card: it goes to the heading, and without one the
    blocks become a single line. A link over an empty line is none in Markdown. sign: what a list begins with, a quote,
    a table or code."""
    parts = [p.strip() for p in txt.split("\n\n") if p.strip()]
    at = next((i for i, p in enumerate(parts) if _TITLE.match(p)), None)
    if at is not None:
        parts[at] = _TITLE.sub(lambda m: f"{m.group(1)} [{m.group(2)}]({href})", parts[at])
    elif not any(sign in p for p in parts):
        parts = [f"[{' '.join(parts)}]({href})"]
    return "\n\n" + "\n\n".join(parts) + "\n\n"


_TITLE = re.compile(r"(#{1,6}) (.+)", re.S)
_SCRIPTS = {"msup": "^", "msub": "_", "msubsup": "_^", "munder": "_", "mover": "^", "munderover": "_^"}
_OPERATORS = frozenset("=+-\u2212\u00b1\u2213\u00d7\u00f7<>\u2264\u2265\u2260\u2248\u2261\u223c\u221d\u2192\u21a6\u21d2\u21d4"
                       "\u2208\u2209\u2282\u2286\u222a\u2229\u2227\u2228")
_MARKS = frozenset("'\u2032\u2033\u2034\u00b0")                       # primes and degrees stand as they are
_UNSEEN = dict.fromkeys(range(0x2061, 0x2065))                 # "times" and the like, not drawn
_FORMULA_TWINS = ("katex-mathml", "MJX_Assistive_MathML")      # KaTeX and MathJax write each formula twice


def _grouped(part: str) -> str:
    return part if len(part) < 2 or part.isdigit() else f"({part})"


_FENCE = re.compile(r"\s*((?:(?:[-*]|\d+\.)\s+)*)(`{3,}|~{3,})(.*)")


def fence_after(line: str, fence: str) -> str:
    """The code fence that is open after this line, "" outside code (CommonMark's rules: it
    closes with the same mark, at least as long, and nothing after it). It can open in the first line of an item."""
    m = _FENCE.match(line) if "```" in line or "~~~" in line else None
    if m is None:
        return fence
    marker, mark, info = m.groups()
    if fence:
        return "" if not marker and mark[0] == fence[0] and len(mark) >= len(fence) and not info.strip() else fence
    return "" if mark[0] == "`" and "`" in info else mark


_BULLETS = re.compile(r"\s*(?:(?:[-*]|\d+\.)\s+)*(?=#)")


def heading(line: str):
    """(level, title) of a Markdown heading line, else None. A heading can stand in an item of a list."""
    marker = _BULLETS.match(line)
    line = line[marker.end():] if marker else line
    level = len(line) - len(line.lstrip("#"))
    if not 1 <= level <= 6 or line[level:level + 1] not in (" ", "\t"):
        return None
    title = line[level:].strip()
    bare = title.rstrip("#")
    if bare != title and (not bare or bare[-1] in " \t"):
        title = bare.rstrip()                   # a closing row of # is not part of the title
    return (level, title) if title else None


def _tidy(text: str) -> str:
    """One space between words, one empty line between paragraphs."""
    out = [""]
    for ln in text.split("\n"):
        ln = ln.strip()
        if ln or out[-1]:
            out.append(_SPACES.sub(" ", ln) if "  " in ln else ln)
    return "\n".join(out).strip()


_SPACES = re.compile(" {2,}")
MAX_INDENT = 40                     # characters: lists and quotes nested deeper are written as deep as this


def to_markdown(root: Node, base_url: str, whole: bool = False) -> str:
    """Markdown of the page's main content; whole: of all of the page, with its menus and comments."""
    return written(WholePage(root) if whole else Main(root, base_url), base_url)


def written(main, base_url: str) -> str:
    """Markdown of what a Main or a WholePage chose."""
    md, n = _MD(base_url, main.gone), main.element
    return md.whole(_tidy(md.blocks(n) if n.tag in ("#root", "noscript") else md.node(n)))


# --- metadata --------------------------------------------------------------------------

@dataclass
class Page:
    url: str
    title: str = ""
    description: str = ""
    canonical: str = ""
    lang: str = ""
    robots: str = ""                                    # every robots <meta>, joined, for reports
    robots_tags: list = field(default_factory=list)     # the same, one entry per element
    og: dict = field(default_factory=dict)
    headings: dict = field(default_factory=dict)
    jsonld_types: list = field(default_factory=list)
    jsonld_errors: int = 0
    jsonld: list = field(default_factory=list)
    microdata: list = field(default_factory=list)
    twitter: dict = field(default_factory=dict)
    feeds: list = field(default_factory=list)
    hreflang: list = field(default_factory=list)
    links: list = field(default_factory=list)
    contact_links: list = field(default_factory=list)   # mailto: and tel: hrefs, as written
    contact_text: str = ""                              # text of <footer> and <address> elements
    images: list = field(default_factory=list)
    markdown: str = ""
    article: str = ""                                   # the text of the article alone, only when asked for
    hidden_text: str = ""                               # only when asked for
    hidden_by: list = field(default_factory=list)
    transparent: int = 0                                # characters of text with opacity 0, still in the Markdown
    folded: int = 0                                     # and behind a tab, an accordion or "read more"
    shown_by_script: bool = False                       # the page is hidden as a whole until a script shows it
    word_count: int = 0
    site_name: str = ""

    @property
    def noindex(self) -> bool:
        return bool(robots_directives(self.robots_tags) & {"noindex", "none"})

    @property
    def nofollow(self) -> bool:
        return bool(robots_directives(self.robots_tags) & {"nofollow", "none"})

    def metadata(self) -> dict:
        return {"title": self.title, "description": self.description,
                "canonical": self.canonical, "lang": self.lang, "robots": self.robots,
                "og": self.og, "headings": self.headings, "jsonldTypes": self.jsonld_types,
                "hreflang": self.hreflang}


def read_jsonld(raw: str):
    """What stands in a JSON-LD script. ValueError when nobody can read it, or nobody who writes it out again."""
    try:
        value = jsontext.loads(raw)
    except RecursionError:
        raise ValueError("nested too deep") from None
    if raw.count("{") + raw.count("[") > MAX_JSONLD_DEPTH and jsontext.deeper(value, MAX_JSONLD_DEPTH):
        raise ValueError("nested too deep")
    return value


def _load_jsonld(raw: str) -> list:
    """The object of one JSON-LD script as a one-item list, or [] when it does not parse."""
    try:
        return [read_jsonld(raw)] if len(raw) <= MAX_JSONLD_CHARS else []
    except ValueError:
        return []


def _jsonld_types(block, out: dict) -> None:
    """Adds the types of the objects on top and of those in an @graph, in the order of the page."""
    stack = [block]
    while stack:
        obj = stack.pop()
        if isinstance(obj, list):
            stack.extend(reversed(obj))
        elif isinstance(obj, dict):
            out.update(dict.fromkeys(type_names(obj)))
            stack.append(obj.get("@graph"))


_WORD = re.compile(r"\w+")
_LINKED_TO = re.compile(r"\]\([^()]*\)")
_ENTITY = re.compile(r"&(#\d+|#x[0-9a-f]+|[a-z][a-z0-9]{1,31});", re.I)


def _unescape_left(s: str) -> str:
    return unescape(s) if s and _ENTITY.search(s) else s


# --- microdata --------------------------------------------------------------------------

# elements whose property value is a URL attribute (HTML Living Standard, microdata section)
_MD_URL_ATTR = {"a": "href", "area": "href", "link": "href", "img": "src", "audio": "src",
                "video": "src", "source": "src", "embed": "src", "iframe": "src", "track": "src",
                "object": "data"}


# Properties whose value is a URL. On <a> and <area> the HTML standard makes every property
# value the href, but shops write <a href="/p/1" itemprop="name">Laptop</a> and mean the text;
# a property not in this list (and not ending in "Url") reads the link text when there is one.
_MD_URL_PROPS = {"url", "image", "logo", "photo", "sameas", "contenturl", "thumbnailurl", "embedurl",
                 "availability", "itemcondition", "pricetype", "additionaltype", "mainentityofpage",
                 "hasmap", "downloadurl", "installurl", "coderepository", "license", "significantlink",
                 "relatedlink", "acceptedpaymentmethod", "businessfunction", "deliverymethod",
                 "itemavailability", "audio", "video", "trailer", "screenshot", "map"}


def _md_url_prop(names) -> bool:
    return any(x.lower() in _MD_URL_PROPS or x.lower().endswith("url") for x in names)


def _md_value(n: Node, base: str, names=(), hidden=str) -> str:
    a = n.attrs
    if "content" in a:                          # <meta content>, and spans that carry one
        return hidden(a["content"].strip()[:MAX_MICRODATA_VALUE])
    attr = _MD_URL_ATTR.get(n.tag)
    if attr and n.tag in ("a", "area") and names and not _md_url_prop(names):
        text = _line(n, MAX_MICRODATA_VALUE)
        if text:
            # listing cards cut long names ("Asus VivoBook...") and keep the whole one in title
            title = _WS.sub(" ", a.get("title") or "").strip()
            stem = text.rstrip(".\u2026 ")
            if title and stem and text != stem and title.startswith(stem) and len(title) > len(stem):
                text = title
            return text[:MAX_MICRODATA_VALUE]
    if attr:
        return absolute(base, a.get(attr))[:MAX_MICRODATA_VALUE]
    if n.tag in ("data", "meter") and "value" in a:
        return hidden(a["value"].strip()[:MAX_MICRODATA_VALUE])
    if n.tag == "time" and a.get("datetime"):
        return a["datetime"].strip()[:MAX_MICRODATA_VALUE]
    return _line(n, MAX_MICRODATA_VALUE)


def _md_item(node: Node, base: str, budget: list, hidden) -> dict:
    """One itemscope element as a JSON-LD-shaped dict: {"@type": "Product", "name": ...}.
    Properties of nested items belong to those items, not to this one."""
    types = node.attrs.get("itemtype", "").split()
    item = {"@type": types[0].rstrip("/").rsplit("/", 1)[-1]} if types else {}
    stack = list(reversed(node.children))
    while stack and budget[0] > 0:
        c = stack.pop()
        if not isinstance(c, Node):
            continue
        props = c.attrs.get("itemprop", "").split()
        scoped = "itemscope" in c.attrs
        if props:
            budget[0] -= 1
            v = _md_item(c, base, budget, hidden) if scoped else _md_value(c, base, props, hidden)
            for name in props[:5]:
                if name not in item:
                    item[name] = v
                elif isinstance(item[name], list):
                    if len(item[name]) < MAX_MICRODATA_VALUES:
                        item[name].append(v)
                else:
                    item[name] = [item[name], v]
        if not scoped:
            stack.extend(reversed(c.children))
    return item


def microdata(root: Node, base: str, hidden=str) -> list:
    """Top-level microdata items (itemscope elements that are not a property of another).
    hidden: what to make of a value that stands in an attribute, for programs, and not in the text."""
    out, budget = [], [MAX_MICRODATA_PROPS]
    for n in root.iter():
        if "itemscope" in n.attrs and "itemprop" not in n.attrs:
            if len(out) >= MAX_MICRODATA_ITEMS or budget[0] <= 0:
                break
            out.append(_md_item(n, base, budget, hidden))
    return out


_IN_SVG, _IN_HEADING, _IN_CONTACT = 1, 2, 4
_AROUND = {"svg": _IN_SVG, "h1": _IN_HEADING, "h2": _IN_HEADING, "h3": _IN_HEADING, "footer": _IN_CONTACT, "address": _IN_CONTACT}


def parse_html(html: str, base_url: str, hidden: bool = False, xml: bool = False, whole: bool = False,
               article: bool = False) -> Page:
    """hidden: take text a visitor does not see out of the Markdown, into hidden_text. xml: the page
    was served as XHTML. whole: write the whole page as Markdown, not only its main content. article: write
    the text of the article alone too (article_text.py), without its headline, byline, date and captions."""
    page = _parse(html, base_url, hidden, xml, whole, article)
    return _parse(html, base_url, hidden, xml, whole, article, page) if isinstance(page, int) else page


def _parse(html: str, base_url: str, hidden: bool, xml: bool, whole: bool, article: bool, itself: int = -1):
    """The page, or which of its hidden elements is the page itself (visible.page_itself), to be read once more so."""
    root = deep = build_tree(html or "", xml, flat=False)
    if flatten(root) and hidden:                # what hides an element may stand far above it
        deep = build_tree(html or "", xml, flat=False)
    page = Page(url=base_url)
    base_tag = next((n for n in root.iter() if n.tag == "base" and n.attrs.get("href")), None)
    base = absolute(base_url, base_tag.attrs["href"]) if base_tag is not None else base_url
    if unusable(base):
        base = base_url
    address = _Addresses(base)
    html_node = root.find(lambda n: n.tag == "html")
    if html_node is not None:
        page.lang = html_node.attrs.get("lang", "").strip()
    page.headings = {"h1": [], "h2": [], "h3": []}
    has_microdata, types, stack, seen = False, {}, [(root, 0)], 0
    while stack:
        n, around = stack.pop()
        t, a = n.tag, n.attrs
        seen += 1
        if not seen % 5000:
            pause()
        if "itemscope" in a:
            has_microdata = True
        if t == "title" and not page.title and not around & _IN_SVG:
            page.title = _WS.sub(" ", n.text()).strip()
        elif t == "meta":
            name = _meta_name(n)
            prop = (a.get("property") or "").lower()
            content = (a.get("content") or "").strip()
            if name == "description" and not page.description:
                page.description = _WS.sub(" ", content)
            elif _is_robots(n):
                page.robots_tags.append(content)
            elif prop.startswith(("og:", "product:", "article:")) and prop not in page.og:
                page.og[prop] = content
            elif name.startswith("twitter:") and name not in page.twitter:
                page.twitter[name] = content
        elif t == "link":
            rel = (a.get("rel") or "").lower().split()
            href = address(a.get("href"))
            if "canonical" in rel and href and not page.canonical:
                page.canonical = href
            elif "alternate" in rel and a.get("hreflang") and href:
                page.hreflang.append({"hreflang": a["hreflang"], "href": href})
            elif ("alternate" in rel and href and len(page.feeds) < 20
                  and (a.get("type") or "").lower() in FEED_TYPES):
                page.feeds.append({"url": href, "type": a["type"].lower(),
                                   "title": (a.get("title") or "")[:200]})
        elif t in ("h1", "h2", "h3"):
            if not around & _IN_HEADING:        # one heading in another: these are done
                for sign in filter(_marks_a_place, n.iter()):
                    sign.children = []
            txt = _line(n, 300)
            if txt:
                page.headings[t].append(txt)
        elif t == "script" and (a.get("type") or "").lower() == "application/ld+json":
            try:
                raw = n.text()
                obj = read_jsonld(raw)
                _jsonld_types(obj, types)
                if len(page.jsonld) < MAX_JSONLD_BLOCKS and len(raw) <= MAX_JSONLD_CHARS:
                    page.jsonld.append(obj)
            except ValueError:
                page.jsonld_errors += 1
        elif t == "a" and a.get("href"):
            href = address(a["href"])
            if is_web(href):
                page.links.append({"url": href, "text": _line(n, 200),
                                   "rel": (a.get("rel") or "").lower()})
            elif href.lower().startswith(("mailto:", "tel:")) and len(page.contact_links) < 200:
                page.contact_links.append(a["href"].strip()[:300])
        elif t == "img":
            src = address(a.get("src") or a.get("data-src"))
            if src:
                page.images.append({"src": src, "alt": a.get("alt") if "alt" in a else None})
        elif t in ("footer", "address") and not around & _IN_CONTACT and len(page.contact_text) < MAX_CONTACT_TEXT:
            # contact details usually live outside <main>, which the markdown keeps to
            page.contact_text += _WS.sub(" ", n.text(most=MAX_CONTACT_TEXT)).strip()[:MAX_CONTACT_TEXT] + "\n"
        around |= _AROUND.get(t, 0)
        stack.extend([(c, around) for c in reversed(n.children) if not isinstance(c, str)])
    page.robots = ",".join(filter(None, map(str.lower, page.robots_tags)))
    # titles double-escaped by the site's CMS ("Q&amp;amp;A" in the source) read "Q&amp;A"
    # after parsing; a literal entity in a title is never what the author meant
    page.title = _unescape_left(page.title)
    page.description = _unescape_left(page.description)
    page.site_name = page.og.get("og:site_name", "")
    if has_microdata:
        page.microdata = microdata(root, base)
    if hidden:
        from . import visible
        taken = visible.take_hidden(deep, itself)
        if deep is not root:
            for part in [deep, *(n for n, _, _ in taken[0])]:
                flatten(part)
            root = deep
    main = WholePage(root) if whole else Main(root, base_url)
    page.markdown = written(main, base)
    if hidden and itself < 0:
        itself = visible.page_itself(taken, lambda: _LINKED_TO.sub("]", written(Main(root, base_url), base) if whole
                                                                   else page.markdown))
        if itself >= 0:
            return itself
    if article:
        from .article_text import ArticleText
        titles = [page.title, page.og.get("og:title", ""), page.twitter.get("twitter:title", ""), *page.headings["h1"]]
        page.article = written(ArticleText(Main(root, base_url) if whole else main, titles), base)
    page.word_count = _WORD.subn("", _LINKED_TO.sub("]", page.markdown))[1]
    if hidden:
        # with little to see, the hidden part may be the page itself: then all of it counts
        everywhere = page.word_count < 50 and not whole
        page.hidden_text, page.hidden_by, page.transparent, page.folded = visible.report(taken, main, base, everywhere)
        page.shown_by_script = taken.by_script
    page.jsonld_types = list(types)
    return page
