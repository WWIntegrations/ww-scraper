"""Parts of a page that a server sent late, put where visitors see them.

React, and what is built on it such as Next.js, sends a page before all of it is ready. For a part that is missing there
is <template id="B:1"> with something to look at until then ("Loading..."). The part follows at the end of the page in
<div hidden id="S:1">, and a line of script behind it puts it into its place: $RC("B:1","S:1"). Read without that, the
article of such a page stands behind the footer, in an element that is hidden.

What the lines ask for is done as React does it (fizz-instruction-set in its source). A part no line asks for stays
where it is.
"""
from __future__ import annotations

import re

# complete a boundary: C, or R with style sheets to wait for; complete a segment: S, the other way round
CALL = re.compile(r'\$R([CRS])\("([^"\\<>]{1,200})","([^"\\<>]{1,200})"')
SIGN = "#sign"                                  # one of the comments around a boundary, kept in the tree until here
_BEGINS, _ENDS = ("$", "$?", "$~", "$!", "&"), ("/$", "/&")
SIGNS = frozenset(_BEGINS + _ENDS)
_RUNS = ("", "text/javascript", "application/javascript", "module")
_APART = ("template", "noscript", "noembed", "noframes", "iframe")      # what stands in these is not in the page


def put_in_place(root) -> None:
    """Works on the tree with the signs in it, and takes them out."""
    there, calls, stack = {}, [], [root]
    while stack:
        n = stack.pop()
        if n.tag == "script":
            if n.attrs.get("type", "").strip().lower() in _RUNS:
                calls += CALL.findall("".join(c for c in n.children if isinstance(c, str)))
        elif "id" in n.attrs:
            there.setdefault(n.attrs["id"], n)
        if n.tag not in _APART:
            stack.extend(c for c in reversed(n.children) if not isinstance(c, str))
    parts, waiting = {}, set()                  # id of the template -> (what comes there, is it a boundary)
    for kind, first, second in calls:
        if kind == "S":
            first, second = second, first
        place, part = there.get(first), there.get(second)
        if place is not None and part is not None and place.tag == "template" and part.tag != "template" and (
                id(place) not in parts and id(part) not in waiting):
            parts[id(place)] = part, kind != "S"
            waiting.add(id(part))
    todo = [root]
    while todo:
        n = todo.pop()
        if id(n) in waiting:                    # not here: where it belongs. So none can come to stand in itself
            continue
        if any(id(c) in parts for c in n.children):
            n.children = _arranged(n, parts, waiting)
        todo.extend(c for c in n.children if not isinstance(c, str))
    for n in root.iter():
        if any(not isinstance(c, str) and c.tag == SIGN for c in n.children):
            n.children = [c for c in n.children if isinstance(c, str) or c.tag != SIGN]


def _arranged(n, parts: dict, waiting: set) -> list:
    """The children of an element with the parts that belong there, and the parts that belong into those."""
    out, reading = [], [[n.children, 0, _ends(n.children)]]
    while reading:
        kids, i, end_of = now = reading[-1]
        if i == len(kids):
            reading.pop()
            continue
        c, now[1] = kids[i], i + 1
        part, boundary = parts.get(id(c), (None, False))
        if part is not None and id(part) in waiting:
            waiting.discard(id(part))
            if boundary:                        # what was there until now goes
                now[1] = end_of.get(i - 1, i) + 1
            reading.append([part.children, 0, _ends(part.children)])
            part.children = []
            continue
        out.append(c)
        if not isinstance(c, str):
            c.parent = n
    return out


def _ends(kids: list) -> dict:
    """Where a boundary begins among these -> where it ends."""
    begun, out = [], {}
    for at, c in enumerate(kids):
        if not isinstance(c, str) and c.tag == SIGN:
            if c.attrs["is"] in _BEGINS:
                begun.append(at)
            elif begun:
                out[begun.pop()] = at
    return out
