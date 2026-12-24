"""Usage signals: what a site says its content may be used for, read per page.

robots.txt answers "may this URL be fetched". A newer family of signals answers a second
question, "what may the content be used for". This module reads the published ones and
gives one answer per purpose with the evidence behind it:

    signal                          where                                   read as
    Content-Usage (IETF aipref)     robots.txt rule, HTTP header            train-ai, ai-use, search
    Content-Signal                  robots.txt rule, HTTP header            ai-train, ai-input, search
    TDMRep (W3C community report)   /.well-known/tdmrep.json, header, meta  1 reserves tdm, train-ai, ai-use
    noai                            X-Robots-Tag, <meta name="robots">      denies train-ai, ai-use
    AI crawler groups in robots.txt `User-agent: GPTBot` + `Disallow`       deny train-ai or ai-use
    RSL licence link                robots.txt, Link header, <link>         recorded, never a permission

Every category is "allowed", "disallowed" or "unknown". Silence is unknown, never allowed.
When statements conflict the denial wins (aipref vocabulary, "Combining Preferences"); inside
TDMRep the more specific place wins (meta over header over file), as its section 6.7 asks.

A signal states a preference. Reading it is not legal advice, and "allowed" is not a licence.
"""
from __future__ import annotations

import json
import re
from urllib.parse import unquote, urlsplit

from .address import absolute, unusable
from .markup import Markup
from .robots import _norm, _pattern, pattern_matches
from .schema import BOOL, OBJ, STR, STRS, many, one_of, shape

# Versions this module was written against; stored with every decision so that an old dataset
# still says which reading of a draft produced it.
SPECS = {"content-usage": "draft-ietf-aipref-attach-05, draft-ietf-aipref-vocab-09",
         "content-signal": "contentsignals.org 2025-09",
         "tdmrep": "W3C CG Final Report 2024-05-10",
         "rsl": "RSL 1.0 (link only)"}

CATEGORIES = ("train-ai", "ai-use", "search", "tdm")
# purpose a run declares -> the category that has to not be disallowed
PURPOSES = {"search": "search", "ai-input": "ai-use", "ai-train": "train-ai", "tdm": "tdm"}

ALLOWED, DISALLOWED, UNKNOWN = "allowed", "disallowed", "unknown"

# Decision.to_dict() in the items of the actors
FIELDS = {**dict.fromkeys(CATEGORIES, one_of(ALLOWED, DISALLOWED, UNKNOWN)),
          "evidence": many(shape("signal source value says", signal=STR, source=STR, value=STR, says=OBJ, pattern=STR)),
          "licenses": many(shape("url source rsl", url=STR, source=STR, rsl=BOOL)), "notes": STRS, "specs": OBJ}
USAGE = {"type": ["object", "null"], "properties": FIELDS, "required": [*CATEGORIES, "evidence"]}

# Crawler tokens whose operators document them as collecting for one of these purposes. A
# site that disallows one of them by name has stated its position on that purpose, so the
# group counts as a denial. It never counts as a permission, and ww-scraper never sends
# any of these names: its own User-Agent stays the same.
AI_AGENTS = {
    "train-ai": ("gptbot", "claudebot", "anthropic-ai", "google-extended", "applebot-extended",
                 "ccbot", "meta-externalagent", "bytespider", "cohere-training-data-crawler"),
    "ai-use": ("chatgpt-user", "claude-user", "perplexity-user", "perplexitybot",
               "meta-externalfetcher", "google-extended"),
}
MAX_EVIDENCE = 40
MAX_VALUE = 300
MAX_TDM_RULES = 2000


# --- structured field dictionary (RFC 9651, the part Content-Usage needs) ---------------------

_KEY = re.compile(r"[a-z*][a-z0-9_\-.*]*")
_TOKEN = re.compile(r"[A-Za-z*][A-Za-z0-9!#$%&'*+\-.^_`|~:/]*")
_NUMBER = re.compile(r"-?\d{1,15}(?:\.\d{1,3})?")
_STRING = re.compile(r'"(?:[\x20\x21\x23-\x5b\x5d-\x7e]|\\["\\])*"')
_BYTES = re.compile(r":[A-Za-z0-9+/=]*:")
_DISPLAY = re.compile(r'%"(?:[\x20\x21\x23\x24\x26-\x7e]|%[0-9a-f]{2})*"')


class _SFError(ValueError):
    pass


def _bare_item(s, i):
    """(("token"|"other", text), next index) of the bare item at s[i:]."""
    c = s[i:i + 1]
    for kind, rx, start in (("other", _STRING, '"'), ("other", _BYTES, ":"), ("other", _DISPLAY, "%")):
        if c == start:
            m = rx.match(s, i)
            if not m:
                raise _SFError("bad item")
            return (kind, m.group(0)), m.end()
    if c == "?":
        if s[i + 1:i + 2] not in ("0", "1") or not s[i + 1:i + 2]:
            raise _SFError("bad boolean")
        return ("other", s[i:i + 2]), i + 2
    if c == "@":
        m = _NUMBER.match(s, i + 1)
        if not m or "." in m.group(0):
            raise _SFError("bad date")
        return ("other", s[i:m.end()]), m.end()
    if c and (c.isdigit() or c == "-"):
        m = _NUMBER.match(s, i)
        if not m:
            raise _SFError("bad number")
        return ("other", m.group(0)), m.end()
    m = _TOKEN.match(s, i)
    if not m:
        raise _SFError("bad token")
    return ("token", m.group(0)), m.end()


def _params(s, i):
    while s[i:i + 1] == ";":
        i += 1
        while s[i:i + 1] == " ":
            i += 1
        m = _KEY.match(s, i)
        if not m:
            raise _SFError("bad parameter")
        i = m.end()
        if s[i:i + 1] == "=":
            _, i = _bare_item(s, i + 1)
    return i


def _ows(s, i):
    while s[i:i + 1] in (" ", "\t") and i < len(s):
        i += 1
    return i


def parse_dictionary(text: str) -> dict:
    """{key: ("token"|"other", text)} of a structured field dictionary; the last value of a
    repeated key wins. Raises ValueError when any part does not parse: the standard says a
    field that fails to parse is ignored as a whole."""
    s = text.strip(" ")
    out, i = {}, 0
    if not s:
        return out
    if not s.isascii():
        raise _SFError("not ASCII")
    while True:
        m = _KEY.match(s, i)
        if not m:
            raise _SFError("bad key")
        key, i = m.group(0), m.end()
        value = ("other", "?1")
        if s[i:i + 1] == "=":
            i += 1
            if s[i:i + 1] == "(":                      # an inner list: valid, but not y or n
                end = i + 1
                while True:
                    while s[end:end + 1] == " ":
                        end += 1
                    if s[end:end + 1] == ")":
                        end += 1
                        break
                    _, end = _bare_item(s, end)
                    end = _params(s, end)
                    if s[end:end + 1] not in (" ", ")"):
                        raise _SFError("bad inner list")
                value, i = ("other", s[i:end]), end
            else:
                value, i = _bare_item(s, i)
        i = _params(s, i)
        out[key] = value
        i = _ows(s, i)
        if i >= len(s):
            return out
        if s[i] != ",":
            raise _SFError("expected a comma")
        i = _ows(s, i + 1)
        if i >= len(s):
            raise _SFError("trailing comma")


def content_usage(text: str) -> dict:
    """{category: allowed|disallowed} of a Content-Usage value; {} when it does not parse."""
    try:
        fields = parse_dictionary(text)
    except ValueError:
        return {}
    out = {}
    for cat in ("train-ai", "ai-use", "search"):
        kind, value = fields.get(cat, ("", ""))
        if kind == "token" and value in ("y", "n"):
            out[cat] = ALLOWED if value == "y" else DISALLOWED
    return out


_SIGNAL_NAMES = {"ai-train": "train-ai", "ai-input": "ai-use", "search": "search"}


def content_signal(text: str) -> dict:
    """{category: allowed|disallowed} of a Content-Signal value (`search=yes, ai-train=no`)."""
    out = {}
    for part in text.split(",")[:50]:
        key, sep, value = part.partition("=")
        cat = _SIGNAL_NAMES.get(key.strip().lower())
        value = value.strip().lower()
        if cat and sep and value in ("yes", "no"):
            verdict = ALLOWED if value == "yes" else DISALLOWED
            # the same key twice with two answers: the denial stands
            out[cat] = DISALLOWED if DISALLOWED in (verdict, out.get(cat)) else verdict
    return out


_READERS = {"content-usage": content_usage, "content-signal": content_signal}


# --- robots directives (X-Robots-Tag, meta robots) --------------------------------------------

_VALUED = ("max-snippet", "max-image-preview", "max-video-preview", "unavailable_after")


def robots_directives(values, token: str = "ww-scraper") -> set:
    """Directives of X-Robots-Tag headers or robots meta tags that apply to `token`.

    values: one string or a list (one entry per header line). `googlebot: noindex` applies to
    googlebot only, for the rest of that header line; `max-image-preview:none` is one
    directive and says nothing about `none`."""
    out = set()
    for value in ([values] if isinstance(values, str) else values or ()):
        ours = True
        for part in value.lower().replace(";", ",").split(","):
            part = part.strip()
            name, sep, rest = part.partition(":")
            name = name.strip()
            if sep and name not in _VALUED:
                if name and " " not in name:
                    ours = name == token
                    part = rest.strip()
                else:
                    continue                  # the tail of a date in unavailable_after
            elif sep:
                part = f"{name}:{rest.strip()}"
            if ours and part:
                out.update([part] if ":" in part else part.split())
    return out


# --- what the page itself says ----------------------------------------------------------------

class _HeadScan(Markup):
    """The few <meta> and <link> elements that carry signals. It stops at <body>: text in
    the body must not be able to write a signal, and most of the page is never read."""

    def __init__(self):
        self.robots, self.tdm, self.licenses = [], {}, []

    def is_raw(self, tag):
        return tag != "noscript"                    # a signal for browsers without scripts is one for us too

    def start(self, tag, attrs, ends):
        if tag == "body":
            self.stopped = True
        elif tag == "meta":
            name = attrs.get("name", "").strip().lower()
            if name in ("robots", "ww-scraper"):
                self.robots.append(attrs.get("content", ""))
            elif name in ("tdm-reservation", "tdm-policy"):
                self.tdm.setdefault(name, attrs.get("content", "").strip())
        elif tag == "link" and "license" in attrs.get("rel", "").lower().split():
            if attrs.get("href") and len(self.licenses) < 10:
                self.licenses.append((attrs["href"].strip(), attrs.get("type", "").strip().lower()))


def scan_head(html: str) -> _HeadScan:
    """Signals in the page's <head>."""
    scan = _HeadScan()
    scan.parse(html[:512 * 1024])
    return scan


_LINK_LICENSE = re.compile(r"<([^<>]{1,2000})>([^<]*)")


def link_header_licenses(value: str) -> list:
    """[(target, type)] of the rel="license" links in a Link header."""
    out = []
    for m in _LINK_LICENSE.finditer((value or "")[:20_000]):
        params = {}
        for p in m.group(2).split(";"):
            k, _, v = p.partition("=")
            params[k.strip().lower()] = v.strip(" \t,").strip('"').lower()
        if "license" in params.get("rel", "").split():
            out.append((m.group(1).strip(), params.get("type", "")))
    return out[:10]


# --- tdmrep.json ------------------------------------------------------------------------------

def parse_tdmrep(text: str):
    """[(normalised pattern, reservation 0|1, policy)] of a tdmrep.json, or None when it is not one."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    rules = []
    for r in data[:MAX_TDM_RULES]:
        if isinstance(r, dict) and isinstance(r.get("location"), str):
            flag = _reservation(r.get("tdm-reservation"))
            try:
                location = _pattern(r["location"])
            except ValueError:                      # a lone surrogate: not a path of any URL
                continue
            if flag is not None:
                policy = r.get("tdm-policy")
                rules.append((location, flag, policy if isinstance(policy, str) else ""))
    return rules


def _reservation(value):
    """0 or 1; None for anything else (the report calls it unset)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value in (0, 1):
        return value
    return int(value) if isinstance(value, str) and value.strip() in ("0", "1") else None


def match_tdmrep(rules, url: str):
    """The first rule whose location matches the URL's path, or None."""
    path = _norm(urlsplit(url).path or "/")
    for rule in rules or ():
        if pattern_matches(rule[0], path):
            return rule
    return None


# --- the decision -----------------------------------------------------------------------------

class Decision:
    """{category: verdict} and the statements behind it."""

    def __init__(self):
        self.evidence: list = []        # capped, for people to read
        self._said: dict = {}           # category -> verdict; a denial is never replaced
        self.licenses: list = []
        self.notes: list = []

    def add(self, signal, source, value, verdicts, pattern=""):
        news = False
        for category, verdict in verdicts.items():
            if self._said.get(category) != DISALLOWED and self._said.get(category) != verdict:
                self._said[category] = verdict
                news = True
        e = {"signal": signal, "source": source, "value": _clean(value), "says": dict(verdicts)}
        if pattern:
            e["pattern"] = _clean(pattern)
        # past the cap only a statement that changed an answer is kept (at most two per category)
        if len(self.evidence) < MAX_EVIDENCE or news:
            self.evidence.append(e)

    def verdict(self, category: str) -> str:
        return self._said.get(category, UNKNOWN)

    def because(self, category: str, verdict: str) -> str:
        """The first statement that gave the verdict, as one short line."""
        for e in self.evidence:
            if e["says"].get(category) == verdict:
                return f"{e['signal']} in {e['source']}: {e['value']}"
        return ""

    def to_dict(self) -> dict:
        d = {c: self.verdict(c) for c in CATEGORIES}
        d["evidence"] = self.evidence
        if self.licenses:
            d["licenses"] = self.licenses
        if self.notes:
            d["notes"] = self.notes
        used = sorted({e["signal"] for e in self.evidence} & set(SPECS))
        if used:
            d["specs"] = {k: SPECS[k] for k in used}
        return d


def _clean(value) -> str:
    text = " ".join(str(value).split())
    return "".join(c if c.isprintable() else "?" for c in text)[:MAX_VALUE]


def _license(d: Decision, base, href, ctype, source):
    url = absolute(base, href)
    if not unusable(url) and len(d.licenses) < 10:
        rec = {"url": _clean(url), "source": source, "rsl": "rsl" in ctype}
        if rec not in d.licenses:
            d.licenses.append(rec)


def from_robots(d: Decision, rules, user_agent: str, url: str) -> None:
    """Signals in robots.txt that apply to url."""
    if rules is None:
        return
    parts = urlsplit(url)
    path = _norm((parts.path or "/") + (("?" + parts.query) if parts.query else ""))
    _, group = rules.group_for(user_agent)
    for signal, read in _READERS.items():
        best, hits = -1, []
        for pattern, value in (group.usage.get(signal, ()) if group is not None else ()):
            if pattern and not pattern_matches(pattern, path):
                continue
            if len(pattern) > best:
                best, hits = len(pattern), []
            if len(pattern) == best:              # equal paths apply separately: denial wins
                hits.append((pattern, value))
        for pattern, value in hits:
            verdicts = read(value)
            if verdicts:
                d.add(signal, "robots.txt", value, verdicts, pattern)
    if group is None or not group.usage:
        others = sorted({t for t, g in rules.groups.items() if g.usage})
        if others:
            # often a site-wide line pasted under the last group: by the rules it is not ours
            d.notes.append("robots.txt has usage signals only for other crawlers: "
                           + _clean(", ".join(others[:5])))
    for category, agents in AI_AGENTS.items():
        named = [a for a in agents if a in rules.groups and not rules.can_fetch(a, url)]
        if named:
            d.add("ai-crawler-group", "robots.txt", "Disallow for " + ", ".join(named),
                  {category: DISALLOWED})
    for href in rules.licenses:
        _license(d, url, href, "rsl", "robots.txt")


def _tdm_verdicts(flag) -> dict:
    # A reservation covers mining and what is built on it; its absence permits mining only.
    # Search is left alone: Article 4 reservations are about text and data mining.
    if flag:
        return {"tdm": DISALLOWED, "train-ai": DISALLOWED, "ai-use": DISALLOWED}
    return {"tdm": ALLOWED}


def decide(url: str, *, rules=None, user_agent: str = "ww-scraper", headers=None,
           robots_tags=(), html: str = "", raw_html: str = "", tdmrep=None,
           tdmrep_note: str = "") -> Decision:
    """All signals for one fetched page. tdmrep: rules from parse_tdmrep, or None when the
    file was not asked for or could not be read (then say why in tdmrep_note)."""
    d, headers = Decision(), headers or {}
    from_robots(d, rules, user_agent, url)
    for name, read in _READERS.items():
        value = headers.get(name)
        if value and read(value):
            d.add(name, "HTTP header", value, read(value))
    # a rendered page may have rewritten its own head: what the server sent counts as well
    heads = [scan_head(h) for h in (raw_html, html) if h]

    tdm = None
    rule = match_tdmrep(tdmrep, url)
    if rule is not None:
        tdm = ("tdmrep.json", rule[1], rule[2], rule[0])
    flag = _reservation(headers.get("tdm-reservation"))
    if flag is not None:
        tdm = ("HTTP header", flag, headers.get("tdm-policy", ""), "")
    metas = [(f, h.tdm.get("tdm-policy", "")) for h in heads
             if (f := _reservation(h.tdm.get("tdm-reservation"))) is not None]
    if metas:
        flag, policy = max(metas, key=lambda x: x[0])
        tdm = ("meta", flag, policy, "")
    if tdm is not None:
        source, flag, policy, pattern = tdm
        d.add("tdmrep", source, f"tdm-reservation={flag}" + (f"; policy {policy}" if policy and flag else ""),
              _tdm_verdicts(flag), pattern)
    if tdmrep_note:
        d.notes.append(_clean(tdmrep_note))

    for source, values in (("HTTP header", robots_tags), ("meta", [v for h in heads for v in h.robots])):
        found = robots_directives(values)
        if "noai" in found:
            d.add("noai", source, "noai", {"train-ai": DISALLOWED, "ai-use": DISALLOWED})
        if "noimageai" in found:
            d.add("noimageai", source, "noimageai (images only)", {})
    for href, ctype in link_header_licenses(headers.get("link", "")):
        _license(d, url, unquote(href) if "%3A" in href[:12] else href, ctype, "Link header")
    for h in heads:
        for href, ctype in h.licenses:
            _license(d, url, href, ctype, "link element")
    return d


def refusal(d: Decision, purpose: str, require_signal: bool = False) -> str:
    """Why a page is left out of a run with this purpose, or ""."""
    category = PURPOSES[purpose]
    verdict = d.verdict(category)
    if verdict == DISALLOWED:
        return f"usage: {purpose} not permitted ({d.because(category, DISALLOWED)})"
    if verdict == UNKNOWN and require_signal:
        note = f"; {d.notes[0]}" if d.notes else ""
        return f"usage: no signal permits {purpose} (requireSignal is on{note})"
    return ""
