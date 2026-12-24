"""JSON that every program can read back.

Pages, APIs and callers send values that Python's reader takes and that no other reader takes once
they are written out again: NaN, Infinity, numbers too large for a float, half of a surrogate pair
(an emoji cut in two). One of them in one item makes a whole export unreadable, or fails to be
written at all. What JSON and UTF-8 cannot hold becomes null and U+FFFD here, as in a browser.
"""
from __future__ import annotations

import json
import math
import re

_HALF = re.compile(r"\\u[dD][89a-fA-F]")


def whole(text: str) -> str:
    """text without halves of surrogate pairs: two that belong together become their character,
    a lone one becomes U+FFFD."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def mended(value):
    """value, read from JSON, with every text whole."""
    text = json.dumps(value, ensure_ascii=False)
    fixed = whole(text)
    return value if fixed is text else json.loads(fixed)


def deeper(value, levels: int) -> bool:
    """Is value nested deeper than so many levels of lists and objects?"""
    inner = [value] if isinstance(value, (dict, list)) else []
    while inner and levels:
        levels -= 1
        inner = [v for x in inner for v in (x.values() if isinstance(x, dict) else x) if isinstance(v, (dict, list))]
    return bool(inner)


def _null(name):
    return None


def _number(text):
    v = float(text)
    return v if math.isfinite(v) else None          # 1e999 is read as infinity


# strict=False: a line break or a tab inside of a string is taken, as search engines take it
_READER = json.JSONDecoder(strict=False, parse_constant=_null, parse_float=_number)


def loads(raw: str):
    """The JSON of a page or an API. ValueError or RecursionError when it cannot be read."""
    raw = whole(raw)
    value = _READER.decode(raw.lstrip("\ufeff"))
    return mended(value) if _HALF.search(raw) else value


def loads_at(raw: str, start: int):
    """The JSON value that begins at raw[start], whatever comes after it."""
    return mended(_READER.raw_decode(raw, start)[0])


def dumps(value, **kw) -> str:
    """value as JSON that every reader takes."""
    kw = {"ensure_ascii": False, **kw}
    try:
        text = json.dumps(value, allow_nan=False, **kw)
    except ValueError:                              # NaN or infinity; a circular value fails again
        plain = json.loads(json.dumps(value, default=kw.get("default")), parse_constant=_null)
        text = json.dumps(plain, **kw)
    return whole(text)


def encode(value, **kw) -> bytes:
    return dumps(value, **kw).encode("utf-8")
