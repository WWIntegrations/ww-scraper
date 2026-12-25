"""robots.txt rules following RFC 9309.

- Groups: one or more `User-agent` lines followed by rules. Groups naming the same
  token are merged. A crawler obeys the group whose token equals its own product token
  (case-insensitive); if there is none, the `*` group; if there is none, no rules. A
  version or a comment behind the token (`User-agent: ww-scraper/2.0`) is not part of it.
- Rules: `Allow` / `Disallow` path patterns with `*` (any run of characters) and a
  trailing `$` (end of the URL path); `%2A` and `%24` are the characters themselves. The
  longest matching pattern wins; on a tie `Allow` wins. An empty pattern is not a rule.
  `/robots.txt` is always fetchable.
- An address that many servers read as another path (`/a/..%2Fprivate`, `/a//private`) has
  to be allowed in both spellings.
- What owners often write in place of the standard is read the way they mean it, and mostly as
  Google reads it: a line without its colon, `Dissallow`, a whole address after `Disallow`.
- Also read: `Sitemap` (anywhere in the file), the non-standard `Crawl-delay`, and the usage
  signals `Content-Usage`, `Content-Signal` (per group, optional path) and `License` (whole
  file). Usage signals never change what may be fetched; ww_scraper/usage.py reads them. None
  of these lines ends a list of `User-agent` lines (RFC 9309, 2.2.4).

Matching is a single left-to-right scan with `str.find` per pattern, so it is linear in
the URL length for each rule and has no regular-expression backtracking.
"""
from __future__ import annotations

import re
from urllib.parse import quote, unquote_to_bytes, urlsplit

_SAFE = "/?=&:@!,;+~'()-._"
_TOKEN = re.compile(r"[\w-]+|\*(?!\S)")
_WHOLE_ADDRESS = re.compile(r"https?://[^/]*", re.I)
_MISTYPED = {"useragent": "user-agent", "user agent": "user-agent",
             **dict.fromkeys(("dissallow", "dissalow", "disalow", "diasllow", "disallaw"), "disallow")}


def _norm(path: str) -> str:
    """Canonical percent-encoding so `/a%3Cd` and `/a%3cd` and `/a<d` compare equal."""
    return quote(unquote_to_bytes(path), safe=_SAFE)


def _pattern(value: str) -> str:
    """A rule in the same spelling. Only what is written as `*`, or as `$` at its end, has a meaning of its own."""
    value = value if value.startswith(("/", "*")) else "/" + value
    end = value.endswith("$")
    return "*".join(map(_norm, value[:-1 if end else None].split("*"))) + "$" * end


def _as_served(path: str) -> str:
    """The path in the reading of a server that decodes it first and then looks for the file: encoded slashes are
    slashes, ".." goes up (also as Java servers have it, "..;x"), and an empty name is none."""
    if "//" not in path and "/." not in path and "%5C" not in path:
        return path
    out: list = []
    names = path.replace("%5C", "/").split("/")
    for name in names:
        bare = name.partition(";")[0]
        if bare == "..":
            del out[-1:]
        elif bare not in ("", "."):
            out.append(name)
    return "/" + "/".join(out) + "/" * (bool(out) and bare in ("", ".", ".."))


def product_token(user_agent: str) -> str:
    """`ww-scraper/0.3 (+https://...)` -> `ww-scraper`."""
    name = (user_agent or "").strip().lower()
    token = _TOKEN.match(name)
    return token[0] if token else name.split(" ")[0]


def pattern_matches(pattern: str, path: str) -> bool:
    """True when the robots pattern matches the start of path (whole path if it ends in $)."""
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    parts = pattern.split("*")
    if not path.startswith(parts[0]):
        return False
    pos = len(parts[0])
    if len(parts) == 1:
        return pos == len(path) if anchored else True
    for part in parts[1:-1]:
        idx = path.find(part, pos)
        if idx < 0:
            return False
        pos = idx + len(part)
    last = parts[-1]
    if anchored:
        return len(path) - len(last) >= pos and path.endswith(last)
    return path.find(last, pos) >= 0


class Group:
    def __init__(self):
        self.agents: list = []
        self.rules: list = []       # (allow: bool, pattern: str)
        self.crawl_delay = None
        self.usage: dict = {}       # signal name -> [(pattern or "", value)]

    def describe(self) -> dict:
        return {"userAgents": list(self.agents),
                "allow": [p for a, p in self.rules if a],
                "disallow": [p for a, p in self.rules if not a],
                "crawlDelay": self.crawl_delay,
                **({"usage": [{"signal": s, "path": p, "value": v} for s, rules in self.usage.items()
                              for p, v in rules]} if self.usage else {})}


class RobotsRules:
    """Parsed robots.txt. The method names match urllib.robotparser where they overlap."""

    def __init__(self, text: str = ""):
        self.groups: dict = {}      # token -> Group (merged)
        self.sitemaps: list = []
        self.licenses: list = []    # License: URLs (RSL); recorded, not evaluated
        self.ignored_lines = 0
        self.parse(text.removeprefix("\ufeff").splitlines() if isinstance(text, str) else text)

    def parse(self, lines) -> None:
        current: list = []          # groups the following rules belong to
        seen_rule = False
        for raw in lines:
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            key, colon, value = line.partition(":")
            if not colon and len(words := line.split()) == 2:
                key, value = words
            key, value = key.strip().lower(), value.strip()
            key = _MISTYPED.get(key, key)
            if key == "user-agent":
                if seen_rule:
                    current, seen_rule = [], False
                if value:
                    current.append(self.groups.setdefault(product_token(value), Group()))
                    if value.lower() not in current[-1].agents:
                        current[-1].agents.append(value.lower())
            elif key in ("allow", "disallow"):
                seen_rule = True
                if not current:
                    self.ignored_lines += 1     # a rule before any User-agent line
                    continue
                if key == "disallow" and (address := _WHOLE_ADDRESS.match(value)):
                    value = value[address.end():] or "/"
                if value:
                    rule = (key == "allow", _pattern(value))
                    for g in current:
                        g.rules.append(rule)
            elif key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if delay >= 0 and delay == delay and delay != float("inf"):
                    for g in current:
                        g.crawl_delay = delay
            elif key in ("content-usage", "content-signal"):
                if not current:
                    self.ignored_lines += 1
                    continue
                pattern = ""
                if value.startswith("/"):           # an optional path, then the preference
                    head = value.split(None, 1)
                    pattern, value = _pattern(head[0]), head[1] if len(head) > 1 else ""
                for g in current:
                    rules = g.usage.setdefault(key, [])
                    if value:
                        rules.append((pattern, value))
            elif key == "license":
                if value and value not in self.licenses and len(self.licenses) < 10:
                    self.licenses.append(value)
            elif key == "sitemap":
                if value and value not in self.sitemaps and len(self.sitemaps) < 1000:
                    self.sitemaps.append(value)
            else:
                self.ignored_lines += 1

    # -- selection ---------------------------------------------------------------------
    def group_for(self, user_agent: str):
        """(token, Group) that applies to user_agent, or (None, None)."""
        token = product_token(user_agent)
        if token and token in self.groups:
            return token, self.groups[token]
        if "*" in self.groups:
            return "*", self.groups["*"]
        return None, None

    def decide(self, user_agent: str, url: str) -> dict:
        """Explain the decision: {"allowed", "group", "rule", "pattern"}."""
        parts = urlsplit(url)
        path = _norm((parts.path or "/") + (("?" + parts.query) if parts.query else ""))
        if path == "/robots.txt":
            return {"allowed": True, "group": None, "rule": "always", "pattern": "/robots.txt"}
        token, group = self.group_for(user_agent)
        if group is None:
            return {"allowed": True, "group": None, "rule": "no-group", "pattern": ""}
        said = self._said(token, group, path)
        name, mark, query = path.partition("?")
        served = _as_served(name) + mark + query
        if said["allowed"] and served != path:
            other = self._said(token, group, served)
            return said if other["allowed"] else other
        return said

    @staticmethod
    def _said(token: str, group: Group, path: str) -> dict:
        best = None                 # (length, allow, pattern)
        for allow, pattern in group.rules:
            if pattern_matches(pattern, path):
                cand = (len(pattern), allow, pattern)
                if best is None or cand[:2] > best[:2]:
                    best = cand
        if best is None:
            return {"allowed": True, "group": token, "rule": "no-match", "pattern": ""}
        return {"allowed": best[1], "group": token,
                "rule": "allow" if best[1] else "disallow", "pattern": best[2]}

    # -- urllib.robotparser-compatible surface ----------------------------------------------
    def can_fetch(self, user_agent: str, url: str) -> bool:
        return self.decide(user_agent, url)["allowed"]

    def crawl_delay(self, user_agent: str):
        _, group = self.group_for(user_agent)
        return group.crawl_delay if group is not None else None

    def site_maps(self):
        return list(self.sitemaps) or None

    def describe(self) -> list:
        return [g.describe() for g in self.groups.values()]
