"""As much of a list of items as fits into so many characters, with a word where something is left out.

    items, longest = excerpt(dataset.iter_items(), 24_000)

One item can be larger than everything a reader has room for: the text of a page, a list with
thousands of links. Leaving such an item out would hide it, and cutting the JSON off would break it.
So the longest values give way first: all of them are cut at the same length, the largest one with
which the items still fit. A cut text ends with "... [cut: 4,000 of 81,234 characters]", lists and
objects say how many entries they keep, and `longest` is the length (None when nothing was cut).
Items that do not fit even then are left for the next call.
"""
from __future__ import annotations

import json

from . import jsontext

LEAST = 300                 # characters every value may have before items are left out
DEEP = 12                   # levels of lists and objects inside of a value


class _Cut:
    """The beginning of a value, and how long the whole of it is."""
    __slots__ = ("part", "whole")

    def __init__(self, part, whole: int):
        self.part, self.whole = part, whole


def _shown(value):
    """value as JSON shows it, with a word where a part of it is missing."""
    if isinstance(value, _Cut):
        note = f"[cut: {len(value.part):,} of {value.whole:,} "
        if isinstance(value.part, str):
            return f"{value.part}... {note}characters]"
        part = _shown(value.part)
        if isinstance(part, dict):
            return {**part, "...": note + "fields]"}
        return part + [f"... {note}entries]"]
    if isinstance(value, dict):
        return {k: _shown(v) for k, v in value.items()}
    return [_shown(v) for v in value] if isinstance(value, list) else value


def _size(value) -> int:
    return len(jsontext.dumps(_shown(value), default=str))


def _trim(value, room: int, depth: int = 0):
    """value itself, or its beginning when its JSON has more than about room characters."""
    part, whole = (value.part, value.whole) if isinstance(value, _Cut) else (value, None)
    if isinstance(part, str):
        kept = part[:room]
        while len(kept) > 20 and len(json.dumps(kept, ensure_ascii=False)) > 1.1 * room + 2:
            kept = kept[:len(kept) * room // len(json.dumps(kept, ensure_ascii=False))]     # line breaks and quotes take two
        return value if len(kept) == len(part) else _Cut(kept, whole or len(part))
    if not isinstance(part, (list, dict)) or not part:
        return value
    if depth == DEEP:
        return _Cut(type(part)(), whole or len(part))
    left, kept, same = room, {}, whole is None
    for key, inner in part.items() if isinstance(part, dict) else enumerate(part):
        short = _trim(inner, max(left, 40), depth + 1)
        left -= _size(short) + (len(str(key)) + 6 if isinstance(part, dict) else 2)
        if left < 0 and kept:
            break
        kept[key], same = short, same and short is inner
    if same and len(kept) == len(part):
        return value
    kept = kept if isinstance(part, dict) else list(kept.values())
    return kept if len(kept) == len(part) and whole is None else _Cut(kept, whole or len(part))


def excerpt(rows, max_chars: int) -> tuple:
    """(items, longest): the first of rows (objects) that fit into max_chars characters of JSON, at
    least one. Reads no more rows than it needs."""
    taken, sizes, total, whole = [], [], 2, True
    for full in rows:
        row = {k: _trim(v, max_chars) for k, v in full.items()}
        size = {k: _size(v) + len(json.dumps(k, ensure_ascii=False)) + 4 for k, v in row.items()}
        total += sum(min(s, LEAST + 50) for s in size.values()) + 4
        if taken and total > max_chars:
            break
        taken.append(row)
        sizes.append(size)
        whole = whole and all(row[k] is v for k, v in full.items())
    values = sorted(s for size in sizes for s in size.values())

    def fits(longest):
        return sum(min(s, longest + 50) for s in values) + 4 * len(taken) + 2 <= max_chars
    if whole and sum(values) + 4 * len(taken) + 2 <= max_chars:
        return taken, None
    low, high = LEAST, max_chars
    while low < high:                               # the largest length with which they fit
        middle = (low + high + 1) // 2
        low, high = (middle, high) if fits(middle) else (low, middle - 1)
    longest = low
    while True:
        items = [_shown({k: _trim(v, longest) if size[k] > longest + 50 else v for k, v in row.items()})
                 for row, size in zip(taken, sizes)]
        if _size(items) <= max_chars or longest <= 20:
            break
        longest = longest * 4 // 5                  # one item of very many fields, or many characters that take two
    if _size(items) > max_chars:
        items = [_shown(_trim(taken[0], max_chars - 60))]
    return items, longest
