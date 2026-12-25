"""Flat XML documents, such as sitemaps and feeds: a list of items, each with a few fields.

There is no XML parser and no DTD here: documents with DOCTYPE/ENTITY declarations are refused, so there
is no external entity and no entity expansion. One pass over the text, linear in its length, whatever it holds.

A field counts only as a direct child of its item. An <image:loc> is not the address of the page, the
<title> of a picture not that of the article. What is not closed is read as far as it goes, and it is
told whether the document came to its end.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}
_ENTITY = re.compile(r"&(#x[0-9a-fA-F]{1,6}|#[0-9]{1,7}|amp|lt|gt|quot|apos);")
LINKS = "link@"                 # key of an item for its <link href=...> elements: their attributes, as text


class FlatXMLError(ValueError):
    pass


@dataclass
class Records:
    root: str                   # local name of the root element
    head: dict = field(default_factory=dict)        # fields outside the items: element -> text
    items: list = field(default_factory=list)       # of each item: element -> text, the first of each name
    whole: bool = False         # the root element was closed


def unescape(s: str) -> str:
    def sub(m):
        e = m.group(1)
        try:
            if e.startswith("#x"):
                return chr(int(e[2:], 16))
            if e.startswith("#"):
                return chr(int(e[1:]))
        except (ValueError, OverflowError):
            return ""
        return _ENTITIES[e]
    return _ENTITY.sub(sub, s) if "&" in s else s


def attribute(attrs: str, key: str) -> str:
    """Value of key="..." in the attributes of a tag."""
    for quote in ('"', "'"):
        marker = f"{key}={quote}"
        i = attrs.find(marker)
        while i > 0 and not attrs[i - 1].isspace():
            i = attrs.find(marker, i + 1)
        if i >= 0:
            end = attrs.find(quote, i + len(marker))
            if end > 0:
                return unescape(attrs[i + len(marker):end])
    return ""


def tokens(xml: str):
    """('text' | 'cdata' | 'tag', value), one after the other. Ends where something is not closed."""
    i, n = 0, len(xml)
    while i < n:
        lt = xml.find("<", i)
        if lt < 0:
            yield "text", xml[i:]
            return
        if lt > i:
            yield "text", xml[i:lt]
        if xml.startswith("<![CDATA[", lt):
            end = xml.find("]]>", lt + 9)
            if end < 0:
                return
            yield "cdata", xml[lt + 9:end]
            i = end + 3
            continue
        if xml.startswith("<!--", lt):
            end = xml.find("-->", lt + 4)
            if end < 0:
                return
            i = end + 3
            continue
        gt = xml.find(">", lt + 1)
        if gt < 0:
            return
        yield "tag", xml[lt + 1:gt]
        i = gt + 1


def read_records(xml: str, forms: dict, wanted, inside=()) -> Records:
    """forms: root element -> element of an item. wanted: elements of an item (and of what stands around the
    items) whose text is kept: "title" with the prefix that the item itself has, "dc:date" with this one.
    inside: elements around the items, such as the <channel> of a feed. Names are compared in lower case."""
    out = item_tag = item = child = text = None
    around = own = ""                           # prefix of the root or of `inside`; prefix that counts here
    deep = 0                                    # elements named like the open child, inside it

    def end_child():
        nonlocal child, text
        if text is not None:
            (out.head if item is None else item).setdefault(key, "".join(text))
        child = text = None

    for kind, value in tokens(xml):
        if kind != "tag":
            if text is not None:
                text.append(value if kind == "cdata" else unescape(value))
            continue
        if value[:1] in ("!", "?", ""):
            if value[:8].upper() == "!DOCTYPE" or value[:7].upper() == "!ENTITY":
                raise FlatXMLError("DOCTYPE/ENTITY declarations are not allowed")
            continue
        closing, alone = value[0] == "/", value[-1] == "/"
        parts = value.strip("/").split(None, 1)
        if not parts:
            continue
        tag, attrs = parts[0].lower(), parts[1] if len(parts) > 1 else ""
        prefix, _, name = tag.rpartition(":")

        if out is None:
            if closing:
                continue
            if name not in forms:
                raise FlatXMLError(f"root element <{name}>")
            out, item_tag, around, own, root = Records(name), forms[name], prefix, prefix, tag
            if alone:
                out.whole = True
                break
        elif closing:
            if tag == child:
                if deep:
                    deep -= 1
                else:
                    end_child()
            elif tag == root or item is not None and name == item_tag and prefix == own:
                end_child()                     # what was still open ends here
                if item is not None:
                    out.items.append(item)
                item, own = None, around
                if tag == root:
                    out.whole = True
                    break
        elif name == item_tag and (item is None or prefix == own):
            end_child()
            if item is not None:                # the one before was never closed
                out.items.append(item)
            item, own = {}, prefix
            if alone:
                out.items.append(item)
                item, own = None, around
        elif child is not None:
            deep += tag == child and not alone
        elif item is None and name in inside:
            around = own = prefix
        elif name == "link" and "href=" in attrs:       # never holds anything, closed or not
            if item is not None and prefix == own:
                item.setdefault(LINKS, []).append(attrs)
        else:
            key = tag if tag in wanted and prefix else name if name in wanted and prefix == own else ""
            child, deep, text = tag, 0, [] if key else None
            if alone:
                end_child()
    if out is None:
        raise FlatXMLError("no root element")
    return out
