"""Tags and text of a page, told apart the way the HTML standard tells them apart.

The standard library has html.parser for this, but what it makes of a broken page changes from one patch
release of Python to the next, and up to 3.12 it turned the link ?a=1&section=2 into ?a=1§ion=2. Here a
page is read the same in every Python.
"""
from __future__ import annotations

import html as _html
import re
import string
from html.entities import html5 as _REFERENCES

from .stopping import pause

# There are no tags in the text of these elements, up to their own end tag ...
RAW = frozenset("script style xmp iframe noscript noembed noframes".split())
ESCAPABLE = frozenset(("textarea", "title"))            # ... but in these &amp; is a & all the same
_NO_TAGS = RAW | ESCAPABLE | {"plaintext"}

_LETTERS = frozenset(string.ascii_letters)
_OPENS = _LETTERS | set("/!?")                          # any other sign behind a < makes it text: 1 < 2
_LOWER = str.maketrans(string.ascii_uppercase + "\0", string.ascii_lowercase + "\ufffd")
_NAME = re.compile(r"[^\t\n\f />]+")
# the end of the tag, or a name and perhaps a value
_ATTRIBUTE = re.compile(r"""[\t\n\f /]*(?:(>)|([^\t\n\f />][^\t\n\f /=>]*)[\t\n\f ]*"""
                        r"""(?:(=)[\t\n\f ]*(?:"([^"]*)"|'([^']*)'|((?!["'\t\n\f ])[^\t\n\f >]*)))?)""")
_ENDLESS = re.compile("&#([0-9]{4000,})")
_REFERENCE = re.compile(r"&(?:#(?:[xX][0-9a-fA-F]+|[0-9]+);?|([a-zA-Z][a-zA-Z0-9]*)([;=]?))")
_EMPTY_COMMENT = re.compile("-?>")
_COMMENT_END = re.compile("--!?>")
_END_OF = {tag: re.compile(rf"</{tag}(?=[\t\n\f />])", re.I | re.A) for tag in RAW | ESCAPABLE}
_SCRIPT_STEP = re.compile(r"<!--(-*>)?|(-->)|<(/?)script(?=[\t\n\f />])", re.I | re.A)


def unescape(text: str) -> str:
    """html.unescape(), also where a number has more digits than Python reads: a sign there is no such sign for."""
    try:
        return _html.unescape(text)
    except ValueError:
        return _html.unescape(_ENDLESS.sub(lambda m: "&#" + (m[1].lstrip("0")[:8] or "0"), text))


def _reference(m) -> str:
    """In an attribute &copy is a sign only where the name ends: ?a=1&copy=2 and &copyright stay as they are."""
    name, sign = m[1], m[2]
    if name and (sign == "=" or name + sign not in _REFERENCES):
        return m[0]
    return unescape(m[0])


def attribute_value(written: str) -> str:
    return _REFERENCE.sub(_reference, written) if "&" in written else written


def _end_of_script(page: str, i: int) -> int:
    """Where the end tag of a script stands. Behind <!-- <script> the next one does not count."""
    level = 0                                           # 1 behind <!--, 2 behind another <script>
    for m in _SCRIPT_STEP.finditer(page, i):
        if m[1] or m[2]:
            level = 0
        elif m[3] is None:
            level = max(level, 1)
        elif not m[3]:
            level = level and 2
        elif level < 2:
            return m.start()
        else:
            level = 1
    return len(page)


class Markup:
    """Reads a page and calls start(), end(), text(), raw_text() and doctype() for what stands in it.
    Processing instructions are passed over, and so are comments of more than two characters."""

    stopped = False                 # set it to read no further

    def start(self, tag: str, attrs: dict, ends: bool) -> None:
        """ends: written as <tag/>. In HTML that means nothing."""

    def end(self, tag: str) -> None:
        pass

    def text(self, data: str) -> None:
        pass

    def raw_text(self, tag: str, data: str) -> None:
        """All the text of a <script>, <title> or another element without tags in it."""
        self.text(data)

    def doctype(self, text: str) -> None:
        pass

    def sign(self, comment: str) -> None:
        """A comment of one or two characters: programs leave them for themselves."""

    def is_raw(self, tag: str) -> bool:
        """Asked behind the start tag of an element without tags in it: is it one here?"""
        return True

    def takes_cdata(self) -> bool:
        """<![CDATA[ ... ]]> is text in XML, SVG and MathML, and a comment in HTML."""
        return False

    def parse(self, page: str) -> None:
        if "\r" in page:
            page = page.replace("\r\n", "\n").replace("\r", "\n")
        i, size, find, names, tags = 0, len(page), page.find, {}, 0
        while i < size and not self.stopped:
            tags += 1
            if not tags % 2000:
                pause()
            at = find("<", i)
            while at >= 0 and page[at + 1:at + 2] not in _OPENS:
                at = find("<", at + 1)
            if at < 0 or at + 2 == size and page[at + 1] == "/":
                at = size
            if at > i:
                data = page[i:at]
                self.text(unescape(data) if "&" in data else data)
                if at == size:
                    return
            closing = page[at + 1] == "/"
            if page[at + 1 + closing] in _LETTERS:
                name = _NAME.match(page, at + 1 + closing)
                tag = names.get(name[0])
                if tag is None:
                    tag = names[name[0]] = name[0].translate(_LOWER)
                i = name.end()
                if page[i:i + 1] == ">":
                    attrs, ends = {}, False
                    i += 1
                else:
                    attrs, ends, i = _attributes(page, i, names)
                    if i < 0:
                        return                          # the page ends inside of the tag: there was none
                if closing:
                    self.end(tag)
                else:
                    self.start(tag, attrs, ends)
                    if tag in _NO_TAGS and self.is_raw(tag):
                        i = self._raw(page, i, tag)
            elif page.startswith("<!--", at):
                m = _EMPTY_COMMENT.match(page, at + 4) or _COMMENT_END.search(page, at + 4)
                i = m.end() if m else size
                if m and 0 < m.start() - at - 4 <= 2:
                    self.sign(page[at + 4:m.start()])
            elif page.startswith("<![CDATA[", at) and self.takes_cdata():
                stop = find("]]>", at + 9)
                stop = size if stop < 0 else stop
                if stop > at + 9:
                    self.text(page[at + 9:stop])
                i = stop + 3
            else:                                       # </>, <!DOCTYPE>, <?php ?>
                i = find(">", at) + 1 or size
                if page[at + 1] == "!" and page[at + 2:at + 9].lower() == "doctype":
                    self.doctype(page[at + 2:i].removesuffix(">"))

    def _raw(self, page, i, tag) -> int:
        if tag == "plaintext":
            stop = len(page)
        else:
            m = _END_OF[tag].search(page, i)
            stop = m.start() if m else len(page)
            if tag == "script" and page.find("<!--", i, stop) >= 0:
                stop = _end_of_script(page, i)
        if stop > i:
            data = page[i:stop]
            self.raw_text(tag, unescape(data) if tag in ESCAPABLE else data)
        return stop


def _attributes(page: str, i: int, names: dict):
    """(attributes, ends with />, where the text goes on). -1 when the page ends inside of the tag."""
    attrs: dict = {}
    while m := _ATTRIBUTE.match(page, i):
        begin, i = i, m.end()
        if m[1]:
            return attrs, page[i - 2] == "/" and i - 2 >= begin, i
        if m.lastindex == 2 and page[i:i + 1] == "=":
            break                                       # a quotation mark without its other half
        name = names.get(m[2])
        if name is None:
            name = names[m[2]] = m[2].translate(_LOWER)
        if name not in attrs:                           # the first one counts
            attrs[name] = attribute_value(m[m.lastindex]) if m.lastindex > 3 else ""
    return attrs, False, -1
