"""Which text of a page a visitor sees, as far as the page itself says it in its tags.

take_hidden() takes out of the tree what an element's own attributes hide: `hidden`, a closed
dialog or popover, and inline styles (display, visibility, font size, places far off the screen, clipping).
`visibility` and `font-size` pass on to the elements inside and can be undone there, as in a browser.
An instruction written in such a place is not something the page tells its readers. What browsers
never show, such as the options of a <datalist>, is no text of a page at all (tree.NOT_TEXT).

What a visitor can open is not hidden: the panel of a tab, the answer under a question, the rest behind
"read more". It stays, and how much text it is is counted. Nor is a page hidden that a script shows as a whole
when it has loaded: page_itself() tells which element that is.

What this cannot see: rules in style sheets, calculated values, text in the colour of its background,
text under another element. A value that cannot be told for sure never shows again what another one
hides. `opacity: 0` is not taken as hidden, because animation libraries put it on ordinary content
until it scrolls into view; how much text it covers is counted instead.
"""
from __future__ import annotations

import re
import string
from itertools import islice
from typing import NamedTuple

from .content import Main, measure
from .extract import written
from .stopping import pause
from .tree import DROP, NOT_TEXT, Node

FAR = -999                      # pixels; nobody scrolls there
READABLE = 2                    # pixels; smaller type is not meant to be read
_NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d{1,3})?"
_UNITS = "px|pt|pc|in|cm|mm|q|r?(?:em|ex|ch|cap|ic|lh)|[sld]?v(?:w|h|i|b|min|max)|cq(?:w|h|i|b|min|max)"
_ZERO = r"[+-]?(?:0+(?:\.0+)?|\.0+)"
_LENGTH = rf"(?:{_NUMBER}(?:{_UNITS}|%)|{_ZERO})"            # only a zero needs no unit
_SIDE = rf"(?:(?!-){_LENGTH}|-0+(?:\.0+)?(?:{_UNITS}|%)?|-\.0+(?:{_UNITS}|%)?)"        # not below zero
_GLOBAL = "initial|inherit|unset|revert|revert-layer"
_SIZES = rf"{_SIDE}|(?:xx?-)?(?:small|large)|xxx-large|medium|smaller|larger"
_INSIDE = "flow|flow-root|table|flex|grid|ruby|math"
_BOX = (rf"none|contents|list-item|inline-block|inline-flex|inline-grid|inline-table|table-row|table-cell|table-caption|"
        rf"table-column|table-column-group|table-row-group|table-header-group|table-footer-group|-webkit-box|"
        rf"-webkit-inline-box|{_INSIDE}|(?:block|inline|run-in)(?: (?:{_INSIDE}))?")
_OVERFLOW = "visible|hidden|clip|scroll|auto"
_FAMILY = rf"""(?:"[^"]*" ?|'[^']*' ?|(?![\w -]*\b(?:{_GLOBAL}|default)\b)[a-z_-][\w -]*)"""
# property -> the values that count: a browser skips a declaration it does not understand, and one
# it may or may not understand (a variable, a calculation) is skipped here
_VALID = {name: re.compile(rf"{values}|{_GLOBAL}", re.A) for name, values in {
    "display": _BOX,
    "visibility": "visible|hidden|collapse",
    "content-visibility": "visible|auto|hidden",
    "opacity": rf"{_NUMBER}%?",
    "font-size": _SIZES,
    "position": "static|relative|absolute|fixed|sticky|-webkit-sticky",
    "overflow": rf"(?:{_OVERFLOW})(?: (?:{_OVERFLOW}))?",
    "overflow-x": "hidden|clip", "overflow-y": "hidden|clip",       # one of them is enough to cut a box off
    "clip": r"auto|rect\([^()]*\)",
    "clip-path": r"none|inset\([^()]*\)",
    "transform": r"none|translate(?:x|y|3d)?\([^()]*\)(?: [a-z0-9]+\([^()]*\))*",
    "translate": rf"none|{_LENGTH}(?: {_LENGTH}){{0,2}}",
    "text-indent": rf"(?:hanging |each-line )*{_LENGTH}(?: hanging| each-line)*",
    **dict.fromkeys(("left", "top", "right", "bottom", "margin-left", "margin-top"), rf"{_LENGTH}|auto"),
    **dict.fromkeys(("inset", "margin"), rf"(?:{_LENGTH}|auto)(?: (?:{_LENGTH}|auto)){{0,3}}"),
    **dict.fromkeys(("width", "height"), rf"{_SIDE}|auto|(?:min|max|fit)-content"),
    **dict.fromkeys(("max-width", "max-height"), rf"{_SIDE}|none|(?:min|max|fit)-content"),
}.items()}
_FONT = re.compile(rf"((?:(?:[a-z-]+|\d{{1,4}}) ){{0,4}})({_SIZES})(?: ?/ ?[a-z0-9.%+-]+)? {_FAMILY}(?:, ?{_FAMILY})*", re.A)
_FONT_WORDS = [re.compile(words) for words in (         # before the size, each kind once
    "italic|oblique", "small-caps", "bold|bolder|lighter|[1-9][0-9]{0,2}|1000", "(?:ultra-|extra-|semi-)?(?:condensed|expanded)")]
_FONT_NAMES = re.compile(rf"caption|icon|menu|message-box|small-caption|status-bar|{_GLOBAL}")
# without a doctype browsers take a number for pixels: it counts where that hides
_BARE = re.compile(rf"(?:^| ){_NUMBER}(?= |\Z)", re.A)
_BARE_HIDES = {**dict.fromkeys(("left", "top", "right", "bottom", "margin", "margin-left", "margin-top", "text-indent"), FAR),
               **dict.fromkeys(("width", "height", "max-width", "max-height"), 1), "font-size": READABLE - 0.01}

_TOKEN = re.compile(r"""/\*.*?(?:\*/|\Z)|\\.|"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?|[()\[\]{};]|"""
                    r"""[^/\\"'()\[\]{};]+|.""", re.S)
_CLOSED_BY = {"(": ")", "[": "]", "{": "}"}
_ESCAPE = re.compile(r"\\(?:([0-9a-f]{1,6})[ \t\n\r\f]?|(.)|\Z)", re.S)
_SPACE = re.compile(r"[ \t\n\r\f]+")
_IMPORTANT = re.compile(r" ?! ?important\Z")
_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)      # other letters stay, as in CSS

_SIZE = re.compile(rf"({_NUMBER})([a-z]{{1,5}}|%)?", re.A)
_PX = {"px": 1, "pt": 4 / 3, "pc": 16, "in": 96, "cm": 37.8, "mm": 3.78, "q": 0.945, "": 1, "rlh": 19}
_OF_PARENT = {"em": 1, "%": 0.01, "ex": 0.5, "ch": 0.5, "ic": 1, "cap": 0.7, "lh": 1.2}
_CLIPPED = re.compile(r"rect\( ?(?:[01](?:px)?(?: ?, ?| |(?= ?\)))){4} ?\)|inset\( ?(?:50|100)%", re.A)
_MOVED = re.compile(rf"translate(?:x|y|3d)?\( ?({_LENGTH})(?: ?, ?({_LENGTH}))?", re.A)
_OPACITY = re.compile(rf"({_NUMBER})(%)?", re.A)
_STEP = {"larger": 1.2, "smaller": 1 / 1.2}
_TAKEN_OVER = ("inherit", "unset", "revert", "revert-layer")        # the parent's value: both properties inherit
_HOLDERS = {"li": "ul", "tr": "table", "tbody": "table", "thead": "table", "tfoot": "table"}
# elements that show something else than the text in them: that text is for other programs, and stays
# as long as it is short enough for a parenthesis or a number
_IN_PLACE_OF = {"rp": 4, "progress": 20, "meter": 20}
_TELLING = frozenset(("dialog", "details", *_IN_PLACE_OF))      # these can be hidden or closed without an attribute that says so
_LEFT_OUT = DROP - {"form"}     # some pages stand in one
_NEVER_SEEN = NOT_TEXT - {"noscript"}       # a page can stand in <aside> and in <noscript> too: ww_scraper/content.py
# Folded away until a click: names of such an element or of the two around it, whole words of them
_FOLDED = frozenset(("accordion accordions answer answers collapse collapsed collapsable collapsible disclosure expandable "
                     "expander faq faqs spoiler tab tabbed tabcontent tabpane tabpanel tabpanels tabs toggle toggles").split())
# and what is laid over the page when it opens, which is no part of its text
_LAID_OVER = frozenset(("alert banner consent cookie cookies dialog drawer dropdown flyout lightbox login menu modal modals "
                        "newsletter offcanvas overlay popover popup signup toast tooltip").split())
_OVER_ROLES = frozenset(("alert", "alertdialog", "dialog", "listbox", "menu", "status", "tooltip"))
_CLOSED = ("display: none", "hidden attribute", "content-visibility: hidden", "visibility: hidden")     # what a script undoes
_CONTROLS = ("aria-controls", "data-target", "data-bs-target")
_TITLES = ("h1", "h2", "h3", "h4", "h5", "h6", "dt")
_ASKS = ("?", "\uff1f", "\u061f")
_QUESTION = 300                 # characters of the longest question
_FEW = 600                      # characters of a page that shows next to nothing
_WIDE = re.compile("[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")      # a character of these says as much as three letters
_NAME_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_NORMAL = (False, 16.0)         # (hidden by visibility, font size in pixels)
_BIGGEST = 10_000.0             # pixels; browsers go no further
_MOST = 1e30                    # a number stays finite, so that a comparison always has an answer


def _plain(m) -> str:
    """What an escape stands for. Anything but a letter, a digit, "-" or "_" would be read as part
    of a word: such a word is none of those that matter here."""
    c = chr(min(int(m.group(1), 16), 0x10FFFF)) if m.group(1) else m.group(2)
    return c if c and c.isascii() and (c.isalnum() or c in "-_") else "\ufffd"


def _declarations(attr: str):
    """The declarations of a style attribute: split at every semicolon outside quotes and brackets."""
    part, closing = [], []
    for m in _TOKEN.finditer(attr):
        token = m.group()
        if token == ";" and not closing:
            yield "".join(part)
            part = []
            continue
        if token in _CLOSED_BY:
            closing.append(_CLOSED_BY[token])
        elif closing and token == closing[-1]:
            closing.pop()
        part.append(" " if token.startswith("/*") else token)
    yield "".join(part + closing[::-1])             # the end of the attribute closes what is open


def styles(attr: str) -> dict:
    """{property: value} of a style attribute the way a browser settles it: `!important` first, then
    the last declaration it understands."""
    out, strong = {}, set()
    for part in _declarations(attr) if attr else ():
        name, _, value = part.translate(_LOWER).partition(":")
        if "\\" in part:
            name, value = _ESCAPE.sub(_plain, name), _ESCAPE.sub(_plain, value).translate(_LOWER)
        name, value = name.strip(" \t\n\r\f").translate(_LOWER), _SPACE.sub(" ", value).strip(" ")
        value, important = _IMPORTANT.subn("", value) if "!" in value else (value, 0)
        if name == "font":
            name, value = "font-size", _font_size(value)
            if not value:
                continue
        elif name not in _VALID:
            continue
        elif not _VALID[name].fullmatch(value):
            bare = [float(v) for v in _BARE.findall(value)] if name in _BARE_HIDES else ()
            value = _BARE.sub(r"\g<0>px", value)
            if not bare or min(bare) > _BARE_HIDES[name] or not _VALID[name].fullmatch(value):
                continue
        if name in strong and not important:
            continue
        out[name] = value
        if important:
            strong.add(name)
    return out


def _font_size(font: str) -> str:
    """The size in a `font` declaration, or "" when a browser would skip it."""
    if _FONT_NAMES.fullmatch(font):
        return font if font in _TAKEN_OVER else "medium"
    m = _FONT.fullmatch(font)
    words = [w for w in m.group(1).split() if w != "normal"] if m else []
    kinds = [next((i for i, kind in enumerate(_FONT_WORDS) if kind.fullmatch(w)), None) for w in words]
    return m.group(2) if m and None not in kinds and len(set(kinds)) == len(kinds) else ""


def _pixels(value: str, parent: float = 16.0):
    """A length in pixels, or None when it depends on something not known here."""
    m = _SIZE.fullmatch(value or "")
    if m is None:
        return None
    number, unit = max(-_MOST, min(float(m.group(1)), _MOST)), m.group(2) or ""
    if unit in _PX:
        return number * _PX[unit]
    if unit in _OF_PARENT:
        return number * _OF_PARENT[unit] * parent
    return number * (16 if unit[0] == "r" else 10)          # of the page's own size, or a share of the window


def _far(value: str) -> bool:
    away = _pixels(value)
    return away is not None and (away <= FAR or value.endswith("%") and away <= -16)      # -100 %


def is_clear(css: dict) -> bool:
    """Is it transparent?"""
    m = _OPACITY.fullmatch(css.get("opacity", ""))
    return m is not None and float(m.group(1)) * (0.01 if m.group(2) else 1) <= 0.05


def _passed_on(state: tuple, css: dict) -> tuple:
    """The state inside an element: what it takes over from its parent and what it changes."""
    hidden, size = state
    seen, value = css.get("visibility", "inherit"), css.get("font-size", "inherit")
    if seen in ("hidden", "collapse"):
        hidden = hidden or not is_clear(css)        # both at once is how animation libraries begin
    elif seen not in _TAKEN_OVER:
        hidden = False
    if value in _STEP:
        size *= _STEP[value]
    elif value not in _TAKEN_OVER:
        known = _pixels(value, size)
        size = known if known is not None else _NORMAL[1]
    return hidden, min(size, _BIGGEST) if size > 1e-6 else 0.0      # nothing times anything stays nothing


def _by_state(state: tuple) -> str:
    hidden, size = state
    if hidden:
        return "visibility: hidden"
    return f"font-size: {size or 0:g}{'px' if size else ''}" if size < READABLE else ""


def _cut_off(n: Node, css: dict, sizes) -> str:
    """What hides an element with everything in it, whatever stands inside."""
    if n.tag in _IN_PLACE_OF and sizes(n) > _IN_PLACE_OF[n.tag]:
        return f"inside <{n.tag}>"
    box = css.get("display", "revert")
    if box == "none":
        return "display: none"
    if css.get("content-visibility") == "hidden":
        return "content-visibility: hidden"
    if box in ("revert", "revert-layer"):           # any other value wins over these attributes
        if "hidden" in n.attrs and n.attrs["hidden"].strip().lower() != "until-found":
            return "hidden attribute"
        if "popover" in n.attrs:
            return "closed popover"
        if n.tag == "dialog" and "open" not in n.attrs:
            return "closed dialog"
    places = [css.get(name, "") for name in ("margin", "margin-left", "margin-top", "translate", "text-indent")]
    if css.get("position") in ("absolute", "fixed", "relative"):
        places += [css.get(name, "") for name in ("inset", "left", "top", "right", "bottom")]
    moved = _MOVED.match(css.get("transform", ""))
    if any(_far(v) for place in places for v in place.split(" ")) or moved and any(_far(v or "") for v in moved.groups()):
        return "off the screen"
    if _CLIPPED.match(css.get("clip", "")) or _CLIPPED.match(css.get("clip-path", "")):
        return "clipped to nothing"
    cut = any(css.get(name, "").startswith(("hidden", "clip")) for name in ("overflow", "overflow-x", "overflow-y"))
    if cut and all(any((v := _pixels(css.get(name, ""))) is not None and v <= 1 for name in (side, "max-" + side))
                   for side in ("width", "height")):
        return "clipped to nothing"
    return ""


def _shown_again(top: Node, state: tuple, sizes) -> list:
    """[(element, the state around it)]: the outermost elements inside a hidden one that their own
    style shows again."""
    out, stack = [], [(c, state) for c in reversed(top.children) if isinstance(c, Node)]
    while stack:
        n, around = stack.pop()
        css = styles(n.attrs.get("style"))
        if n.tag in _NEVER_SEEN or _cut_off(n, css, sizes):
            continue
        inside = _passed_on(around, css)
        if _by_state(inside):
            stack.extend((c, inside) for c in reversed(n.children) if isinstance(c, Node))
        else:
            out.append((n, around))
    return out


def _split(top: Node, shown: list) -> Node:
    """Leave in `top` only the elements of `shown` and what holds them; the rest is returned, in
    elements of the same kind."""
    keep, holders = {id(n) for n in shown}, set()
    for n in shown:
        n = n.parent
        while id(n) not in holders:
            holders.add(id(n))
            if n is top:
                break
            n = n.parent
    out = Node(top.tag, top.attrs, top.parent)
    stack = [(top, out)]
    while stack:
        n, rest = stack.pop()
        stay = []
        for c in n.children:
            if isinstance(c, Node) and id(c) in keep:
                stay.append(c)
            elif isinstance(c, Node) and id(c) in holders:
                stay.append(c)
                rest.children.append(Node(c.tag, c.attrs, rest))
                stack.append((c, rest.children[-1]))
            else:
                rest.children.append(c)
        n.children = stay
    return out


class _Folds:
    """The question whether a visitor can open an element that is hidden now. Nothing is read twice for it: a page can
    hide a hundred thousand elements in one."""

    def __init__(self, root: Node):
        self._root, self._folded, self._before, self._controlled = root, {}, {}, None

    def __call__(self, n: Node, why: str) -> bool:
        if why not in _CLOSED or _laid_over(n):
            return False
        if n.attrs.get("role") == "tabpanel" or n.attrs.get("id") in self._ids():
            return True
        around = n
        for _ in range(3):
            if around is None:
                break
            if id(around) not in self._folded:
                self._folded[id(around)] = bool(_words(around) & _FOLDED)
            if self._folded[id(around)]:
                return True
            around = around.parent
        return self._answers(n)

    def _ids(self) -> set:
        """Those of the elements that a control on the page opens."""
        if self._controlled is None:
            self._controlled = {i.lstrip("#") for n in self._root.iter() for name in _CONTROLS if name in n.attrs
                                for i in n.attrs[name].split()} - {""}
        return self._controlled

    def _answers(self, n: Node) -> bool:
        """<div>Do you ship abroad?</div><div hidden>Yes ..., or a heading with a button in it"""
        if n.parent is None:
            return False
        if id(n.parent) not in self._before:
            kids = [c for c in n.parent.children if isinstance(c, Node) and c.tag not in _NEVER_SEEN]
            self._before[id(n.parent)] = {id(c): last for last, c in zip(kids, kids[1:])}
        last = self._before[id(n.parent)].get(id(n))
        if last is None:
            return False
        said = ""
        for c in islice(last.inside(), 40):         # a question holds no more, and what is longer would be read again and again
            if not isinstance(c, str):
                if last.tag in _TITLES and (c.tag == "button" or c.attrs.get("role") == "button" or "aria-expanded" in c.attrs):
                    return True
            elif len(said) + len(c) > _QUESTION:
                return False
            else:
                said += c
        return said.rstrip().endswith(_ASKS)


def _words(n: Node) -> set:
    return {w.lower() for name in ("class", "id") for w in _NAME_PARTS.findall(n.attrs.get(name, ""))}


def _laid_over(n: Node) -> bool:
    return n.tag == "dialog" or n.attrs.get("role") in _OVER_ROLES or bool(_words(n) & _LAID_OVER)


def _how_much(text: str) -> int:
    return len("".join(text.split())) + (0 if text.isascii() else 2 * len(_WIDE.findall(text)))


class Taken(NamedTuple):
    found: list                 # [(element, why, where it stood)], in the order of the page
    clear: list                 # the transparent elements, which stay
    folded: list                # those that stay because a visitor can open them
    by_script: bool             # is the page hidden as a whole until a script shows it?


def page_itself(taken: Taken, seen) -> int:
    """Which of the hidden elements is the page: the one that holds many times of what is to be seen, where that is next
    to nothing. A script shows it. seen(): the text to be seen. -1: none is."""
    much = [(0 if why not in _CLOSED or _laid_over(n) else _how_much(n.text(but=_NEVER_SEEN)), -i)
            for i, (n, why, _) in enumerate(taken.found)]
    most, i = max(much, default=(0, 0))
    if most < _FEW:
        return -1
    little = _how_much(seen())
    return -i if little < _FEW and little * 4 <= most else -1


def take_hidden(root: Node, page: int = -1) -> Taken:
    """Take what a visitor does not see out of the tree. page: that of the hidden elements is the page itself."""
    measured, by_script = {}, False

    def sizes(n) -> int:                            # few pages have an element that is asked for
        if not measured:
            measured.update(measure(root, ()))
        return measured[id(n)].chars if id(n) in measured else 0
    found, clear, folded, gone, stack, seen, folds = [], [], [], {}, [(root, _NORMAL, False, False)], 0, _Folds(root)
    while stack:
        seen += 1
        if not seen % 2000:
            pause()
        n, around, in_clear, in_fold = stack.pop()
        a = n.attrs
        if not ("style" in a or "hidden" in a or "popover" in a or n.tag in _TELLING or around[0] or around[1] < READABLE):
            if n.children:                          # nothing to tell: most elements of a page
                stack.extend([(c, around, in_clear, in_fold) for c in n.children[::-1]
                              if isinstance(c, Node) and c.tag not in _NEVER_SEEN])
            continue
        css = styles(a.get("style"))
        why, inside = _cut_off(n, css, sizes), _passed_on(around, css)
        again = _shown_again(n, inside, sizes) if not why and _by_state(inside) else []
        why = why or _by_state(inside)
        if why and not again and (n.tag in ("html", "body") or len(found) == page):
            by_script = by_script or why in _CLOSED
            why, inside, page = "", _NORMAL, -1
        if not why and _can_be_opened(n) or why and not again and folds(n, why):
            if not in_fold:
                folded.append(n)
            in_fold, inside, why = True, (False, inside[1]), ""
        if why:
            if again:
                found.append((_split(n, [d for d, _ in again]), why, n.parent))
                stack.extend((d, state, in_clear, in_fold) for d, state in reversed(again))
            else:
                found.append((n, why, n.parent))
                gone.setdefault(id(n.parent), (n.parent, set()))[1].add(id(n))
            continue
        if not in_clear and is_clear(css):
            clear.append(n)
            in_clear = True
        stack.extend((c, inside, in_clear, in_fold) for c in reversed(n.children)
                     if isinstance(c, Node) and c.tag not in _NEVER_SEEN)
    for parent, ids in gone.values():
        parent.children = [c for c in parent.children if id(c) not in ids]
    return Taken(found, clear, folded, by_script)


def _can_be_opened(n: Node) -> bool:
    """Browsers do that themselves, without a script."""
    return n.tag == "details" and "open" not in n.attrs or n.attrs.get("hidden", "").strip().lower() == "until-found"


def _chars(n: Node) -> int:
    return len(" ".join(n.text().split()))


def report(taken: Taken, main, base_url: str, all_of_it: bool = False) -> tuple:
    """(the hidden text as Markdown, [what hides it], characters of transparent text, characters of text behind a tab,
    an accordion or "read more"): of the main content, or of the whole page."""
    (found, clear, folded, _), in_text = taken, _in_text(main, all_of_it)
    there = [(n, why) for n, why, parent in found if (n.tag != "form" or all_of_it) and in_text(parent)
             and any(ch.isalnum() for ch in n.text())]
    parts = []
    for n, _ in there:
        if n.tag in _HOLDERS:                       # a row or an item alone would lose its form
            holder = Node(_HOLDERS[n.tag])
            holder.children.append(n)
            n = holder
        parts.append(written(Main(n, base_url, alone=True), base_url))
    faint = sum(_chars(n) for n in clear if in_text(n))
    away = sum(_chars(n) - sum(_chars(c) for c in n.children if isinstance(c, Node) and (n.tag, c.tag) == ("details", "summary"))
               for n in folded if in_text(n))
    return "\n\n".join(filter(None, parts)), list(dict.fromkeys(why for _, why in there)), faint, max(0, away)


def _in_text(main, all_of_it: bool):
    """The question whether an element stands in the part of the page that is written out. The elements of one page
    can stand thousands deep: none is asked twice."""
    known = {id(None): all_of_it} if all_of_it else {id(None): False, id(main.element): True}

    def in_text(n) -> bool:
        way = []
        while id(n) not in known:
            way.append(id(n))
            if n.tag in _LEFT_OUT if all_of_it else n.tag in NOT_TEXT or id(n) in main.gone:
                known[id(n)] = False
                break
            n = n.parent
        there = known[id(n)]
        known.update(dict.fromkeys(way, there))
        return there
    return in_text
