"""Addresses the way a browser reads them, in one spelling.

Pages, headers, sitemaps and feeds write addresses with line breaks and backslashes, in letters of any
script, with "..", too long, or broken. What robots.txt is asked about, what the SSRF guard looks up and
what goes out must be the same address. A broken one must not end a run, and none may reach a terminal or
a log with characters that nobody sees.
"""
from __future__ import annotations

import functools
import re
import string
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from .jsontext import whole

MAX_ADDRESS = 8192                          # common servers refuse longer ones
MAX_SHOWN = 2000                            # characters of one in a report, a log or an answer
INVALID = "invalid address"
_EDGES = "".join(map(chr, range(0x21)))     # control characters and the space
_BREAKS = re.compile(r"[\t\r\n]")
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]*):", re.I | re.A)
_NO_PLACE = ("javascript", "data", "vbscript")
_START = re.compile(r"(?:https?:)?(/*)", re.I | re.A)
_HOME = re.compile(r"https?://[^/?#\\]+/")
# most addresses are written the way absolute() returns them: that costs one look
_TIDY = re.compile(r"https?://(?:[a-z0-9-]+\.)*[a-z][a-z0-9-]*(?:/(?![./]|%2)(?:[\w!$&'()*+,.:=@~-]|%[0-9a-fA-F]{2})*)+"
                   r"(?:\?(?:[\w!$&'()*+,./:;=?@~-]|%[0-9a-fA-F]{2})+)?", re.A)
_NETLOC = re.compile(r"(.*@)?(\[[^\]]*\]|[^:]*):?(.*)", re.S)
_NOT_IN_HOST = re.compile(r"[^!-~]|[#%/:<>?@\[\\\]^|]")
_PORTS = {"http": "80", "https": "443"}
_PERCENT = re.compile(r"%([0-9a-f]{2})", re.I)
_LONE_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")
_SENT_AS_IS = "!$%&'()*+,/:;=?@"             # besides letters, digits and -._~
_PLAIN = frozenset(string.ascii_letters + string.digits + "-._~")
_NOTHING = urlsplit("")


def visible(text: str) -> str:
    """With spaces and the characters nobody sees (control codes, direction marks, ...) percent-encoded."""
    if text.isprintable() and " " not in text:
        return text
    return "".join(c if c.isprintable() and c != " " else quote(c, safe="") for c in whole(text))


def brief(url: str) -> str:
    """For people and models to read: a site decides how long its addresses are, not how long a report is."""
    url = visible(url[:MAX_SHOWN + 1])
    return url if len(url) <= MAX_SHOWN else url[:MAX_SHOWN] + "..."


def split(url: str):
    """urlsplit() that never raises: every part of an address it cannot read is empty."""
    try:
        return urlsplit(url)
    except ValueError:                      # http://[
        return _NOTHING


def absolute(base: str, ref: str) -> str:
    """The address that ref means on the page at base; "" when it is empty, a script or data. A broken web
    address comes back too, for a report to name it: unusable() tells."""
    ref = ref or ""
    if _TIDY.fullmatch(ref):
        return ref
    if ref.startswith(("/", "http://", "https://")) and (home := _HOME.match(base)):
        base = home[0]                      # no more of the page counts, and its menu is on every page of the site
        if ref[0] == "/" and _TIDY.fullmatch(url := base[:-1] + ref):
            return url
    return (_absolute if len(base) + len(ref) < 1000 else _absolute.__wrapped__)(base, ref)


@functools.lru_cache(4096)
def _absolute(base: str, ref: str) -> str:
    ref = _BREAKS.sub("", ref.strip(_EDGES))
    scheme = _SCHEME.match(ref)
    scheme = scheme[1].lower() if scheme else ""
    if not ref or scheme in _NO_PLACE:
        return ""
    if scheme in ("", *_PORTS):
        path = re.split("[?#]", ref, maxsplit=1)[0]
        ref = path.replace("\\", "/") + ref[len(path):]
        start, home = _START.match(ref), split(base).scheme
        if len(start[1]) > 1 or scheme and scheme != home:                      # https:///example.com
            rest, scheme = ref[start.end():], scheme or home
            ref = (scheme and scheme + ":") + "//" + rest
            if rest[:1] in ("", "?", "#"):                                      # "http://", never filled in
                return visible(ref)
    try:
        parts = urlsplit(urljoin(base, ref))
    except ValueError:
        return visible(ref)
    if parts.scheme in _PORTS:
        netloc = _netloc(parts.scheme, parts.netloc)
        if not netloc:                                                          # http://:80/
            return visible(ref)
        path, query = (_LONE_PERCENT.sub("%25", x) if "%" in x else x for x in (parts.path, parts.query))
        parts = parts._replace(netloc=netloc, path=_path(path), query=query)
    return visible(urlunsplit(parts))


def _netloc(scheme: str, netloc: str) -> str:
    user, host, port = _NETLOC.fullmatch(netloc).groups()
    host = visible(host if host.isascii() else _ascii(host)).lower()
    port = port.lstrip("0") or port[:1]
    return (user or "") + (_ipv4(host) or host) + (f":{port}" if port not in ("", _PORTS[scheme]) else "")


def _ipv4(host: str) -> str:
    """The usual spelling of an IPv4 address that is written in another one browsers accept: 0x7f.1 or
    2130706433 for 127.0.0.1. "" for everything else."""
    parts = host.removesuffix(".").split(".")
    if len(parts) > 4 or not parts[-1][:1].isdigit():
        return ""
    numbers = []
    for part in parts:
        base = 16 if part.startswith("0x") else 8 if part[:1] == "0" else 10
        digits = part.removeprefix("0x").lstrip("0")
        if not part.isalnum() or len(digits) > 11:
            return ""
        try:
            numbers.append(int(digits or "0", base))
        except ValueError:
            return ""
    *first, last = numbers
    if any(n > 255 for n in first) or last >= 256 ** (4 - len(first)):
        return ""
    whole_number = last + sum(n << 8 * (3 - i) for i, n in enumerate(first))
    return ".".join(str(whole_number >> shift & 255) for shift in (24, 16, 8, 0))


def _ascii(host: str) -> str:
    """The name that DNS knows. When there is none, the letters are percent-encoded: unusable() then says so."""
    import idna                             # comes with requests
    if len(host) < 254:
        for name in (lambda: idna.encode(host, uts46=True), lambda: host.encode("idna")):       # 2nd: emoji
            try:
                return name().decode()
            except UnicodeError:
                pass
    return quote(whole(host), safe=string.punctuation)


def _path(path: str) -> str:
    """Without "." and "..", which may be percent-encoded, and with one slash at the start. Whoever sends the
    request takes them out anyway, and robots.txt has to be asked about what is sent."""
    if "/." not in path and "/%2" not in path and not path.startswith("//"):
        return path
    out: list = []
    segments = path.split("/")
    for segment in segments:
        name = segment.lower().replace("%2e", ".")
        if name == "..":
            del out[-1:]
        elif name != ".":
            out.append(segment)
    if name in (".", ".."):
        out.append("")                      # a directory
    return "/" + "/".join(out).lstrip("/")


def redirect_target(current: str, location: str) -> str:
    """Where a Location header leads. Header bytes arrive as Latin-1 characters, but servers write UTF-8;
    bytes that are neither go back to the server as they came."""
    try:
        raw = location.encode("latin-1")
        location = raw.decode("utf-8")
    except UnicodeDecodeError:
        location = "".join(chr(b) if b < 0x80 else f"%{b:02X}" for b in raw)
    except UnicodeEncodeError:              # decoded before it came here
        pass
    return absolute(current, location)


def unusable(url: str) -> str:
    """Why this address cannot be asked for, "" when only the network can tell."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme not in _PORTS:
            return "scheme not allowed"
        if parts.username or parts.password:
            return "credentials in URL"
        if (not host or len(url) > MAX_ADDRESS or parts.port == 0
                or "[" not in parts.netloc and _NOT_IN_HOST.search(host)):
            return INVALID
    except ValueError:                      # http://[, http://example.com:x/
        return INVALID
    return ""


def no_start(url: str) -> str:
    """Why no run can begin at what somebody gave as an address, else ""."""
    url = absolute("", url)
    if not is_web(url):
        return "not a web address (expected https://...)"
    return INVALID if unusable(url) == INVALID else ""


def is_web(url: str) -> bool:
    """A web address, also a broken one."""
    return split(url).scheme in _PORTS or unusable(url) == INVALID


def one_spelling(text: str) -> str:
    """A path or a query, the same for all that goes out as the same request: %7E and ~, | and %7C, %c5%bc
    and %C5%BC and the letter."""
    def plain(m):
        char = chr(int(m[1], 16))
        return char if char in _PLAIN else m[0].upper()
    return _PERCENT.sub(plain, quote(whole(text), safe=_SENT_AS_IS))
