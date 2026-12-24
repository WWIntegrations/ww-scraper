"""PoliteCrawler: the only way ww-scraper actors fetch pages.

Per request it enforces, in this order: scheme + SSRF check (on every redirect hop),
robots.txt for the hop's origin (cached), a per-host minimum interval (raised by
robots Crawl-delay), retries with backoff on 429/5xx that honour Retry-After, a
content-type filter and a byte limit. There is no switch to skip robots.txt.

Pacing adapts per host: a 429 or 503 doubles that host's interval for the rest of the
run (up to MAX_ADAPTIVE_INTERVAL), and every SPEED_UP_AFTER plain successes ease it back
by a quarter. It never drops below the configured interval or the robots Crawl-delay,
so a server that struggles is asked less often, and one that recovers is not punished.
"""
from __future__ import annotations

import codecs
import collections
import concurrent.futures
from email.utils import parsedate_to_datetime
import fnmatch
import itertools
import os
import re
import threading
import time
import traceback
from dataclasses import dataclass, field
from html import escape

import requests
from urllib3.util import Timeout

from .address import INVALID, MAX_ADDRESS, absolute, redirect_target, split, unusable
from .compliance import (USER_AGENT, MAX_CRAWL_DELAY, MIN_INTERVAL_FLOOR, HostPaused, PoliteSession, RobotsCache,
                         RobotsEntry, SSRFBlocked, by_bom, check_target, host_allowed, is_loopback_host, let_go,
                         origin_of, network_reason, pace_key, parse_retry_after, pieces, pin_session, too_much,
                         too_slow)
from .archive import NOINDEX_NOTE, NOT_KEPT
from .robots import RobotsRules
from .stopping import stoppable
from .storage import MemoryRequestQueue, StorageError, disk_error, normalize_url
from .usage import PURPOSES, UNKNOWN, decide, parse_tdmrep, refusal, robots_directives

HTML_TYPES = ("text/html", "application/xhtml+xml")
RETRY_CODES = (429, 500, 502, 503, 504)
# The server says it is overloaded: slow down for this host, not only for this request.
THROTTLE_CODES = (429, 503)
MAX_ADAPTIVE_INTERVAL = 60.0
ADAPTIVE_FIRST_STEP = 0.5
SPEED_UP_AFTER = 10
# pages a parallel crawl may hold while it waits for an earlier, slower one: of one host this many
# per worker (with 1 the workers stand still behind every slow page), of all hosts together MAX_WAITING
AHEAD = 2
NEW_HOST = 20           # pages of a host after which it is taken as known
MAX_WAITING = 100
MAX_WAITING_BYTES = 32 * 1024 * 1024
MAX_ADDED = 100_000
MIN_REPEATS = 50        # addresses of pages it had already that a crawl fetches before it ends, for a small max_pages
REDIRECT_CODES = (301, 302, 303, 307, 308)
NOINDEX = "noindex: the page asks to be left out"
_NOT_A_TYPE = re.compile(r"[^\w.+/*-]")
# errors that are of the moment, not of the page
_MAY_PASS = re.compile(r"(network|dns|timeout): |(robots: robots\.txt unreachable \()?HTTP "
                       r"((408|425|429|5\d\d)\b|\d{3}: \S+ asked for a pause)")
_CUT = "network: connection broken in the middle of the page"
_SKIP_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".pdf", ".zip",
             ".gz", ".tar", ".mp4", ".mp3", ".webm", ".mov", ".avi", ".woff", ".woff2",
             ".ttf", ".css", ".js", ".json", ".xml", ".dmg", ".exe")


def machine_load():
    """(1-minute load average per CPU, share of memory available or None). Memory is read
    from /proc/meminfo where it exists (Linux); elsewhere only the load is known."""
    try:
        load = os.getloadavg()[0] / max(1, os.cpu_count() or 1)
    except OSError:
        load = 0.0
    free = None
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            info = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in fh if ":" in line)}
        free = info["MemAvailable"] / info["MemTotal"]
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        pass
    return load, free


class LoadScaler:
    """Concurrency that follows the machine: starts at 2 (or 1) and, every `interval`
    seconds, adds a worker while the load per CPU is under `low` and memory is fine, and
    drops one when the load is over `high` or less than `min_free` of memory is available.
    It never goes above the run's maxConcurrency, and per-host spacing is not affected:
    more workers only help a crawl that spans several hosts."""

    def __init__(self, maximum: int, *, low=0.6, high=0.9, min_free=0.1, interval=2.0, probe=machine_load):
        self.maximum = max(1, int(maximum))
        self.value = min(2, self.maximum)
        self.low, self.high, self.min_free, self.interval, self.probe = low, high, min_free, interval, probe
        self._next = 0.0
        self.changes = 0

    def current(self) -> int:
        now = time.monotonic()
        if now < self._next:
            return self.value
        self._next = now + self.interval
        load, free = self.probe()
        tight = free is not None and free < self.min_free
        if (load > self.high or tight) and self.value > 1:
            self.value -= 1
            self.changes += 1
        elif load < self.low and not tight and self.value < self.maximum:
            self.value += 1
            self.changes += 1
        return self.value


@dataclass
class FetchResult:
    url: str
    final_url: str = ""
    status: int = 0
    not_modified: bool = False   # 304 to a conditional request: body unchanged, not read
    headers: dict = field(default_factory=dict)
    set_cookies: list = field(default_factory=list)
    body: bytes = b""
    content_type: str = ""
    redirects: list = field(default_factory=list)
    error: str = ""
    blocked: bool = False      # refused by robots.txt or the SSRF guard (never fetched)
    elapsed_ms: int = 0
    rendered: bool = False     # body is the DOM after scripts ran (UTF-8)
    duplicate: bool = False    # a redirect led to a page the crawl already has (not fetched)
    artifacts: dict = field(default_factory=dict)   # {"screenshotKey", "pdfKey"} in the run's KV store
    robots_tags: list = field(default_factory=list)  # X-Robots-Tag, one entry per header line
    usage: object = None       # usage.Decision, when the crawler reads usage signals
    excluded: bool = False     # left out, by the run's purpose or because it says noindex: the body was dropped
    follow: list = field(default_factory=list)   # links of an excluded page, still followed
    served: list = field(default_factory=list)   # <meta name="robots"> as served, when the body is the DOM after scripts

    @property
    def ok(self) -> bool:
        return not self.error and 200 <= self.status < 300

    @property
    def failure(self) -> str:
        """Why this page could not be read, for FAILED_REQUESTS: a wrong address must not end as a silent, empty success."""
        return self.error or (f"HTTP {self.status}" if self.status >= 400 else "")

    @property
    def is_html(self) -> bool:
        return self.content_type in HTML_TYPES

    @property
    def directives(self) -> set:
        """Directives that address every crawler or ww-scraper by name, from X-Robots-Tag and, of a rendered page,
        from the page before its scripts ran."""
        header = self.robots_tags or (self.headers or {}).get("x-robots-tag", "")
        return robots_directives(header) | robots_directives(self.served)

    @property
    def noindex(self) -> bool:
        return bool(self.directives & {"noindex", "none"})

    @property
    def nofollow(self) -> bool:
        return bool(self.directives & {"nofollow", "none"})

    def text(self) -> str:
        if self.rendered:
            return self.body.decode("utf-8", "replace")
        return decode_body(self.body, (self.headers or {}).get("content-type", ""))

    def page(self, hidden: bool = False, whole: bool = False, article: bool = False):
        """The page in it (ww_scraper.extract.Page). hidden: the text it hides from its visitors goes to
        hidden_text instead of the Markdown. whole: the Markdown is that of the whole page, not of its main content.
        article: the text of the article alone comes with it, in `article`."""
        from .extract import parse_html
        return parse_html(self.text(), self.final_url or self.url, hidden=hidden, whole=whole, article=article,
                          xml=not self.rendered and self.content_type == "application/xhtml+xml")


@dataclass
class Drawn:
    """What came of a page in the browser (visit.py), beside what its FetchResult says."""
    raw: str                    # the page before its scripts ran
    note: str = ""              # in a replay: why the content of the page was not kept
    requests: int = 0
    bytes: int = 0
    sites: list = field(default_factory=list)       # pages it was to go on to, when their robots.txt was asked for
    trail: list = field(default_factory=list)       # the pages it went on to; the last one is shown
    left: object = None         # the FetchResult of the page that led there
    answer: object = None       # how the server answered for the last one (archive.ArchivedResponse)
    cut: bool = True            # the run was stopped before the page was done

    def facts(self, shown: bool) -> dict:
        """For the archive."""
        return {"requests": self.requests, "bytes": self.bytes, "sites": self.sites, "trail": self.trail,
                "cut": self.cut, "shown": shown}


def may_pass(error: str) -> bool:
    """Is this the error of a server that was down or a connection that was lost? Then it is worth asking again."""
    return _MAY_PASS.match(error) is not None


_META_CHARSET = re.compile(rb"<meta[^>]{0,300}?charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]{2,40})", re.I)
_XML_ENCODING = re.compile(rb"<\?xml\s[^>]{0,200}?encoding\s*=\s*[\"']([A-Za-z0-9_.:-]{2,40})")
# Codecs a page may choose, by Python's name: the legacy encodings of the WHATWG Encoding
# Standard. Nothing else Python can decode (punycode is quadratic, unicode_escape rewrites the
# text) is reachable from a header or a <meta>. Values: the wider code page browsers use.
_PAGE_CODECS = {name: name for name in (
    "utf-8", "utf-16", "utf-16-le", "utf-16-be", "cp866", "iso8859-2", "iso8859-3", "iso8859-4",
    "iso8859-5", "iso8859-6", "iso8859-7", "iso8859-8", "iso8859-10", "iso8859-13", "iso8859-14",
    "iso8859-15", "iso8859-16", "koi8-r", "koi8-u", "mac-roman", "mac-cyrillic", "cp874", "cp1250",
    "cp1251", "cp1252", "cp1253", "cp1254", "cp1255", "cp1256", "cp1257", "cp1258", "gbk", "gb18030",
    "big5", "big5hkscs", "euc_jp", "iso2022_jp", "shift_jis", "cp932", "euc_kr", "cp949")}
_PAGE_CODECS.update({"iso8859-1": "cp1252", "ascii": "cp1252", "iso8859-9": "cp1254", "tis-620": "cp874",
                     "gb2312": "gbk", "shift_jis": "cp932", "euc_kr": "cp949", "big5": "big5hkscs"})


def _codec(label: str) -> str:
    try:
        return _PAGE_CODECS.get(codecs.lookup(label).name, "")
    except (LookupError, ValueError):
        return ""


def decode_body(body: bytes, content_type: str = "") -> str:
    """Text of a response: byte order mark, then the charset of the Content-Type header, then
    the one the page declares in <meta> within its first 1024 bytes or in its XML declaration,
    else UTF-8."""
    text = by_bom(body)
    if text is not None:
        return text
    name = ""
    for part in content_type.split(";")[1:]:
        k, _, v = part.strip().partition("=")
        if k.strip().lower() == "charset" and v:
            name = _codec(v.strip('"\' '))
    if not name:
        m = _META_CHARSET.search(body[:1024]) or _XML_ENCODING.match(body[:1024])
        name = _codec(m.group(1).decode("ascii")) if m else ""
        if name.startswith("utf-16"):       # it could not have been read as ASCII if it were
            name = "utf-8"
    return body.decode(name or "utf-8", "replace")


def _header_lines(resp, name: str) -> list:
    raw = getattr(resp, "raw", None)
    try:
        lines = list(raw.headers.getlist(name))
    except AttributeError:
        lines = []
    one = resp.headers.get(name)
    return lines or ([one] if one else [])


def _hits_every_page(e) -> bool:
    """A full disk, no memory left: the next page would fare no better."""
    return isinstance(e, (StorageError, MemoryError)) or disk_error(e)


def read_head(res, resp) -> None:
    """What the headers of an answer say about the page."""
    res.headers = {k.lower(): v for k, v in resp.headers.items()}
    res.set_cookies = _cookie_flags(resp)
    res.robots_tags = _header_lines(resp, "X-Robots-Tag")
    res.content_type = _NOT_A_TYPE.sub("?", (res.headers.get("content-type") or "").split(";")[0].strip().lower())[:100]


def _cookie_flags(resp) -> list:
    """Set-Cookie names + attribute flags only; cookie values are never kept."""
    raw = getattr(resp, "raw", None)
    values = []
    try:
        values = raw.headers.getlist("Set-Cookie") if raw is not None else []
    except AttributeError:
        v = resp.headers.get("Set-Cookie")
        values = [v] if v else []
    out = []
    for v in values:
        parts = [p.strip() for p in v.split(";")]
        name = parts[0].split("=", 1)[0][:100] if parts else ""
        attrs = {p.split("=", 1)[0].lower(): (p.split("=", 1)[1] if "=" in p else True)
                 for p in parts[1:] if p}
        out.append({"name": name, "secure": "secure" in attrs, "httponly": "httponly" in attrs,
                    "samesite": str(attrs.get("samesite", "")) or None})
    return out


MAX_VALIDATOR = 200


def conditional_headers(validator) -> dict:
    """If-None-Match / If-Modified-Since from a stored {"etag", "lastModified"}.

    The values came from a server earlier and are sent back to it, so anything that is not
    a short single line of printable ASCII (or not an HTTP date) is dropped, not sent."""
    out = {}
    if not isinstance(validator, dict):
        return out
    etag, modified = validator.get("etag"), validator.get("lastModified")
    if (isinstance(etag, str) and 0 < len(etag) <= MAX_VALIDATOR
            and all(" " <= c <= "~" for c in etag)):
        out["If-None-Match"] = etag
    if isinstance(modified, str) and 0 < len(modified) <= MAX_VALIDATOR:
        try:
            parsedate_to_datetime(modified)
        except (TypeError, ValueError, IndexError):
            pass
        else:
            if all(" " <= c <= "~" for c in modified):
                out["If-Modified-Since"] = modified
    return out


def validator_of(headers) -> dict:
    """{"etag", "lastModified"} worth keeping from a response, or {}."""
    kept = conditional_headers({"etag": (headers or {}).get("etag"),
                                "lastModified": (headers or {}).get("last-modified")})
    return {k: v for k, v in (("etag", kept.get("If-None-Match")),
                              ("lastModified", kept.get("If-Modified-Since"))) if v}


class PoliteCrawler:
    def __init__(self, ctx=None, *, session=None, min_interval: float = 1.0,
                 allow_loopback: bool = None, max_retries: int = 3, backoff_base: float = 1.0,
                 max_backoff: float = 30.0, max_bytes: int = 5 * 1024 * 1024,
                 timeout: float = 20, max_redirects: int = 10, log=None,
                 body_timeout: float = None):
        self.ctx = ctx
        self.session = session or (ctx.session if ctx else PoliteSession(MIN_INTERVAL_FLOOR))
        self.allow_loopback = (ctx.allow_loopback if ctx and allow_loopback is None
                               else bool(allow_loopback))
        pin_session(self.session, self.allow_loopback)  # connect only to validated IPs
        self.min_interval = float(min_interval)
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.max_backoff = self.session.limiter.patience = max_backoff
        self.max_bytes = max_bytes
        self.timeout = timeout
        # `timeout` bounds each wait for the server, body_timeout the whole answer
        self.body_timeout = float(body_timeout) if body_timeout else max(60.0, 3 * float(timeout))
        self.max_redirects = max_redirects
        self.log = log or (ctx.log if ctx else None)
        self.stats = ctx.stats if ctx else {"requests": 0, "retries": 0, "robotsBlocked": 0,
                                            "ssrfBlocked": 0, "failed": 0, "pages": 0,
                                            "bytes": 0, "items": 0}
        self._hosts_seen: set = set()
        self._stats_lock = getattr(ctx, "stats_lock", None) or threading.Lock()
        self.session.limiter.count = self._inc          # requests and bytes, robots.txt and redirects included
        # Adaptive pacing: host -> the interval it may never go below, and its success streak.
        self.adaptive = True
        self.dedupe = True           # crawl(): skip URLs leading to a page already crawled
        self._base: dict = {}
        self._streak: dict = {}
        self._pace_lock = threading.Lock()
        self.default_concurrency = 1
        self.autoscale = False       # True: concurrency follows the machine's load (LoadScaler)
        self.render = False          # True: HTML pages are re-read through headless Chrome;
        #                              "auto": only pages that look script-built (see needs_render)
        self.render_wait_ms = 3000
        self.accept_language = ""    # passed to the browser too, so a render keeps the language
        # waitForSelector, actions, screenshot ("viewport"/"fullPage"), format, pdf: see render.render_page
        self.browser: dict = {}
        self._auto: dict = {}         # host -> [pages rendered by "auto", renders that helped]
        self._auto_lock = threading.Lock()
        # url -> {"etag", "lastModified"}: GETs of these URLs are conditional, a 304 is "unchanged"
        self.validators: dict = {}
        # url -> links seen the last time: followed when the page answers 304 (no body to parse)
        self.known_links: dict = {}
        self.archive = getattr(ctx, "archive", None)     # ArchiveWriter: keep what is served
        self.replay = getattr(ctx, "replay", None)       # ArchiveReader: answer from an archive
        self.allow_hosts = getattr(ctx, "allow_hosts", None)        # a set, or None for every host
        self.robots = RobotsCache(self.session, allow_loopback=self.allow_loopback,
                                  on_fetch=self._host_setup_origin, on_entry=self._robots_read,
                                  source=self._archived_robots if self.replay is not None else None,
                                  allow_hosts=self.allow_hosts)
        # what the content is for ("search", "ai-input", "ai-train", "tdm"; see usage.py). When
        # set, a page whose published signals rule that out is dropped before any actor sees it.
        self.purpose = getattr(ctx, "purpose", "") or ""
        self.require_signal = bool(getattr(ctx, "require_signal", False))
        self.read_usage = False      # True: fill FetchResult.usage also without a purpose
        self.reads_noindex = True    # False: crawl() keeps what a page marked noindex says to itself (Actor.reads_noindex)
        self._tdmrep: dict = {}
        self._tdmrep_gates: dict = {}
        self._tdmrep_lock = threading.Lock()

    def _inc(self, key: str, n: int = 1) -> None:
        with self._stats_lock:
            self.stats[key] = self.stats.get(key, 0) + n

    def _robots_read(self, origin, entry) -> None:
        """Did the network answer at all? A run where nothing did ends FAILED (actor.py)."""
        self._inc("unreached" if entry.status == "network-error" else "answered")
        if self.archive is not None:
            self.archive.note(origin + "/robots.txt", "robots", {
                "status": entry.status, "httpStatus": entry.http_status, "reason": entry.reason,
                "server": entry.server, "text": entry.text, "requests": entry.requests, "bytes": entry.bytes})

    # -- archive and replay (archive.py) -------------------------------------------------
    def _archived_robots(self, origin):
        d = self.replay.note(origin + "/robots.txt", "robots")
        if d is None:
            return RobotsEntry("network-error", reason=NOT_KEPT)
        for name in ("requests", "bytes"):              # the budgets of the run end it at the same page
            self._inc(name, d.get(name, 0))
        return RobotsEntry(d["status"], RobotsRules(d["text"]) if d["status"] == "ok" else None,
                           d["httpStatus"], d["reason"], d["server"], d["text"])

    def _refused_target(self, url: str):
        """check_target, whose answer depends on DNS: noted in an archive, read back in a replay."""
        if self.replay is not None:
            said = self.replay.note(url, "target")
            return said["reason"] if said else (unusable(url) or None)
        reason = check_target(url, self.allow_loopback, self.session.limiter.check)
        if reason and self.archive is not None:
            self.archive.note(url, "target", {"reason": reason})
        return reason

    def _keep(self, method, url, resp, res, body, drawn=None) -> None:
        """One response into the archive, and what came of it in the browser (visit.Drawn). body None: it was not read,
        or must not be kept."""
        if drawn is not None:
            self.archive.note(url, "rendered", drawn.facts(res.rendered))
        if drawn is not None and drawn.left is not None:        # the page of this address led on to the one in res
            self._keep_answer(method, url, resp, drawn.left, drawn.left.body)
            rid = self._keep_answer("browser", res.final_url, drawn.answer, res, None if body is None else drawn.answer.body)
        else:
            rid = self._keep_answer(method, url, resp, res, body)
        if rid and res.rendered:
            self.archive.rendered(url, res.body, rid)

    def _keep_answer(self, method, url, resp, res, body) -> str:
        """Of a page that is not kept its links are. XML and JSON are kept although the header says noindex: sitemaps are
        often served with it, and a run reads them for addresses. Returns the id of the record, "" without the body."""
        note = "" if body is not None else res.error
        if body is not None and res.is_html:
            says, noindex = self._robots_of(res)
            if noindex:
                self.archive.note(url, "page", {"robots": says, "links": [link["url"] for link in res.page().links]})
                body, note = None, NOINDEX_NOTE
        elif body is not None and res.noindex and not re.search(r"\b(xml|json)\b", res.content_type):
            body, note = None, NOINDEX_NOTE
        elif res.follow:
            self.archive.note(url, "page", {"links": res.follow})
        raw = getattr(resp, "raw", None)
        try:
            headers = list(raw.headers.items())
        except (AttributeError, TypeError):
            headers = list(resp.headers.items())
        read = getattr(getattr(resp, "answer", None), "weight", 0)
        rid = self.archive.response(method, url, resp.status_code, headers, body, note, read)
        return rid if body is not None else ""

    @staticmethod
    def _robots_of(res) -> tuple:
        """(its <meta name="robots">, as served and as the scripts left them; whether they or the headers say noindex)."""
        from .extract import meta_robots
        says = [*res.served, *meta_robots(res.text())]
        return says, res.noindex or bool(robots_directives(says) & {"noindex", "none"})

    def _as_noted(self, res, note: str) -> None:
        """In a replay, for a page whose content was not kept: the same outcome again, for the reason that was noted."""
        said = self.replay.note(res.final_url, "page") or {}
        res.error, res.body = note, b""
        if note.startswith("usage: "):
            res.excluded = res.blocked = True
            res.follow = said.get("links") or []
            self._inc("usageExcluded")
            if self.ctx is not None:
                self.ctx.record_excluded(res.final_url, note)
        elif note == NOINDEX_NOTE:
            self._inc("notKept")
            if res.is_html:             # the page is there: say noindex again, and where it leads to
                res.error, res.body = "", "".join([
                    *(f'<meta name="robots" content="{escape(x)}">' for x in said.get("robots") or ["noindex"]),
                    *(f'<a href="{escape(x)}"></a>' for x in said.get("links") or ())]).encode("utf-8")
        elif note.startswith("archive: ") or note == "body not read":
            res.error = NOT_KEPT
            self._inc("notArchived")

    # -- usage signals (usage.py) ------------------------------------------------------
    def tdmrep(self, url: str):
        """(rules | None, note) of the origin's /.well-known/tdmrep.json, asked for once."""
        origin = origin_of(url)
        with self._tdmrep_lock:
            gate = self._tdmrep_gates.setdefault(origin, threading.Lock())
        with gate:
            if origin not in self._tdmrep:
                self._tdmrep[origin] = self._read_tdmrep(origin)
            return self._tdmrep[origin]

    def _read_tdmrep(self, origin: str):
        res = self.fetch(origin + "/.well-known/tdmrep.json", accept_types=None,
                         max_bytes=512 * 1024, _helper=True)
        if res.status in (404, 410) and not res.error:
            return [], ""
        if res.error or not res.ok:
            return None, f"tdmrep.json not read: {res.error or f'HTTP {res.status}'}"
        rules = parse_tdmrep(res.text())
        if rules is None:
            # many sites answer 200 with their home page for any path: that is no file
            return ([], "") if res.is_html else (None, "tdmrep.json is not a valid file")
        return rules, ""

    def usage_decision(self, res, html: str = "", raw_html: str = ""):
        """usage.Decision for a fetched response. tdmrep.json costs a request per origin, so
        without a purpose it is read only when read_usage is "full"."""
        rules, note = None, ""
        if self.purpose or self.read_usage == "full":
            rules, note = self.tdmrep(res.final_url)
        else:
            note = "tdmrep.json not asked for (set a purpose to include it)"
        entry = self.robots.get(res.final_url)
        return decide(res.final_url, rules=entry.parser, user_agent=USER_AGENT, headers=res.headers,
                      robots_tags=res.robots_tags, html=html, raw_html=raw_html, tdmrep=rules,
                      tdmrep_note=note)

    def _usage_gate(self, res, raw: str = "") -> bool:
        """Read the signals; True when the run's purpose rules the page out. The body is then
        gone, so no actor, dataset or child run can store it by mistake."""
        html = res.text() if res.is_html else ""
        try:
            res.usage = self.usage_decision(res, html, raw)
            why = refusal(res.usage, self.purpose, self.require_signal) if self.purpose else ""
        except Exception as e:  # noqa: BLE001 - signals are hostile text: a reader that trips over one
            # costs this page, not the run, and with a purpose an unread signal is not a permission
            res.usage = None
            why = f"usage: the signals of this page could not be read ({type(e).__name__})" if self.purpose else ""
            if self.log:
                self.log.warning(f"{res.final_url}: usage signals could not be read: {type(e).__name__}: {e}")
        if not why:
            return False
        self._leave_out(res, res.page() if res.is_html else None, why, "usageExcluded")
        return True

    def _leave_out(self, res, doc, why: str, count: str) -> None:
        """What the page says is gone from here on. Where it links to is not: neither a usage signal nor noindex is about
        that."""
        if doc is not None and not doc.nofollow and not res.nofollow:
            res.follow = [link["url"] for link in doc.links]
        res.body, res.excluded, res.blocked, res.error = b"", True, True, why
        self._inc(count)
        if self.ctx is not None:
            for key in res.artifacts.values():
                self.ctx.kv.delete(key)
            self.ctx.record_excluded(res.final_url, why, res.usage)
        res.artifacts = {}

    def _may_keep(self, res) -> bool:
        return self.reads_noindex or not self._robots_of(res)[1]

    def _left_of(self, res, doc) -> str:
        """What the crawl leaves of a page that asks for it: its text (noindex), where it leads (nofollow)."""
        text = not self.reads_noindex and (res.noindex or doc is not None and doc.noindex)
        links = res.nofollow or doc is not None and doc.nofollow
        return " ".join(["noindex"] * bool(text) + ["nofollow"] * bool(links))

    def admit(self, res, doc):
        """The page for an actor. None when it is marked noindex and the actor does not read such pages: the actor then
        learns that the page is there (res.excluded), not what it says."""
        if not res.ok or "noindex" not in self._left_of(res, doc):
            return doc
        self._leave_out(res, doc, NOINDEX, "noindex")
        return None

    # -- politeness -------------------------------------------------------------------
    def _effective_interval(self, host: str) -> float:
        if self.allow_loopback and is_loopback_host(host):
            return max(0.0, self.min_interval)
        return max(MIN_INTERVAL_FLOOR, self.min_interval)

    def _host_setup_origin(self, origin: str) -> None:
        self._host_setup(pace_key(split(origin).hostname))

    def _host_setup(self, host: str) -> None:
        if host in self._hosts_seen:
            return
        self._hosts_seen.add(host)
        base = self._effective_interval(host)
        with self._pace_lock:
            self._base[host] = base
        self.session.limiter.set_interval(host, base)

    def _apply_crawl_delay(self, url: str, entry) -> None:
        delay = entry.crawl_delay()
        if delay:
            host = pace_key(split(url).hostname)
            delay = min(delay, MAX_CRAWL_DELAY)
            with self._pace_lock:
                self._base[host] = max(self._base.get(host, 0.0), delay)
                cur = self.session.limiter.interval(host)
                self.session.limiter.set_interval(host, max(cur, delay))

    def _slow_down(self, host: str) -> None:
        """The host answered 429/503: double its interval for the rest of the run."""
        if not self.adaptive:
            return
        with self._pace_lock:
            cur = self.session.limiter.interval(host)
            new = min(MAX_ADAPTIVE_INTERVAL, max(cur * 2, cur + ADAPTIVE_FIRST_STEP))
            self._streak[host] = 0
            if new > cur:
                self.session.limiter.set_interval(host, new)
        if new > cur:
            self._inc("throttled")
            if self.log:
                self.log.info(f"{host} is overloaded: interval {cur:.2f}s -> {new:.2f}s")

    def _speed_up(self, host: str) -> None:
        """A plain success: after a streak, ease the interval back toward its floor."""
        if not self.adaptive:
            return
        with self._pace_lock:
            base = self._base.get(host, self._effective_interval(host))
            cur = self.session.limiter.interval(host)
            if cur <= base:
                self._streak[host] = 0
                return
            self._streak[host] = self._streak.get(host, 0) + 1
            if self._streak[host] < SPEED_UP_AFTER:
                return
            self._streak[host] = 0
            new = max(base, cur * 0.75)
            self.session.limiter.set_interval(host, new if new - base > 0.01 else base)

    def _sleep(self, seconds: float) -> None:
        """Raises RunAborted when the run is stopped meanwhile."""
        self.session.limiter.nap(seconds)

    def _request(self, method: str, url: str, headers=None):
        """(response | None, error). Retries 429/5xx and network errors."""
        if self.replay is not None:
            self._inc("requests")
            resp = self.replay.response(method, url)
            if resp is not None:
                return resp, ""
            failed = self.replay.note(url, "error")
            if failed is None:
                self._inc("notArchived")
            return None, failed["error"] if failed else NOT_KEPT
        last_err = ""
        host = pace_key(split(url).hostname)
        patience = Timeout(self.body_timeout, self.timeout, self.timeout)
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.session.request(method, url, stream=True, allow_redirects=False,
                                            timeout=patience, headers=headers)
            except SSRFBlocked as e:
                self._inc("ssrfBlocked")
                return None, f"ssrf: {e}"
            except HostPaused as e:             # another worker was told so meanwhile
                return None, str(e)
            except ValueError:                  # requests is stricter about some addresses
                return None, INVALID
            except requests.RequestException as e:
                if too_much(e):
                    return None, "too-large: too many headers, or too long ones"
                if too_slow(e):                 # it would hold up the run as long again
                    return None, f"timeout: headers not complete after {self.body_timeout:.0f} s"
                last_err = f"network: {network_reason(e)}"
                if attempt < self.max_retries:
                    self._inc("retries")
                    self._sleep(min(self.max_backoff, self.backoff_base * 2 ** attempt))
                    continue
                return None, last_err
            if resp.status_code in THROTTLE_CODES:
                self._slow_down(host)
            elif resp.status_code < 400:
                self._speed_up(host)
            if why := self.session.limiter.paused(host):
                if self.log:                    # it asked to come back later than anybody waits
                    self.log.warning(f"{why}: until then nothing is sent to it")
                return resp, ""
            if resp.status_code in RETRY_CODES and attempt < self.max_retries:
                wait = parse_retry_after(resp.headers.get("Retry-After"))
                if wait is None:
                    wait = min(self.max_backoff, self.backoff_base * 2 ** attempt)
                let_go(resp)
                self._inc("retries")
                if self.log:
                    self.log.info(f"HTTP {resp.status_code} {url}: retry in {wait:.1f}s")
                if resp.status_code in THROTTLE_CODES:
                    self.session.limiter.hold(host, wait)       # the host is busy, not this page
                else:
                    self._sleep(wait)
                continue
            return resp, ""
        return None, last_err or "retries exhausted"

    def _body(self, resp, limit: int):
        """(the body, "") or (None, why there is none)."""
        buf = bytearray()
        try:
            for chunk in pieces(resp, 16 * 1024, limit):
                buf += chunk
                if len(buf) > limit:
                    return None, f"too-large: > {limit} bytes"
        except requests.exceptions.ContentDecodingError:
            return None, "content-encoding: the body cannot be decompressed"
        except requests.RequestException as e:
            if too_slow(e):
                return None, f"timeout: body not complete after {self.body_timeout:.0f} s"
            if too_much(e):
                return None, "too-large: more came with the page than it holds"
            return None, f"{_CUT} ({type(e).__name__})"
        finally:
            if self.replay is not None:
                self._inc("bytes", len(buf))
        return bytes(buf), ""

    # -- fetch ------------------------------------------------------------------------
    def fetch(self, url: str, accept_types=HTML_TYPES, read_body: bool = True,
              method: str = "GET", max_bytes: int = None, skip_target=None,
              _helper: bool = False) -> FetchResult:
        """Fetch url following redirects manually (each hop SSRF- and robots-checked).
        accept_types=None accepts any content-type. skip_target(url) -> True stops before
        following a redirect to url (the crawl already has that page)."""
        res = self._follow(url, accept_types, read_body, method, self.max_bytes if max_bytes is None else max_bytes,
                           skip_target, _helper)
        if not res.duplicate and not _helper:
            self._inc("addresses")          # what the run asked for, whatever came of it (checks.py)
        return res

    def _paused(self, method: str, url: str, host: str) -> str:
        """Why nothing goes to this host for now, "" when it may. Noted in an archive, read back in a replay."""
        if self.replay is not None:
            said = None if self.replay.answered(method, url) else self.replay.note(url, "paused")
            return said["reason"] if said else ""
        why = self.session.limiter.paused(host)
        if why and self.archive is not None:
            self.archive.note(url, "paused", {"reason": why})
        return why

    def _refusal(self, method: str, url: str) -> tuple:
        """(why this address is not asked for, "" when it may be; the name of the counter for it). For every hop, also
        those of the browser, in this order: nobody hears of a host that is not allowed, neither its DNS nor itself."""
        host = pace_key(split(url).hostname)
        if why := self._host_refused(url):
            return why, "hostBlocked"
        if why := self._paused(method, url, host):
            return why, "hostPaused"
        if reason := self._refused_target(url):
            return {"unresolvable host": ("dns: unresolvable host", "unreached"),
                    INVALID: (INVALID, "")}.get(reason, (f"ssrf: {reason}", "ssrfBlocked"))
        self._host_setup(host)
        allowed, why = self.robots.allowed(url)
        if not allowed:
            unread = self.robots.get(url).status == "network-error"
            return (f"network: {why}", "robotsUnread") if unread else (f"robots: {why}", "robotsBlocked")
        self._apply_crawl_delay(url, self.robots.get(url))
        return "", ""

    def _host_refused(self, url: str) -> str:
        host = pace_key(split(url).hostname)
        return "" if self.allow_hosts is None or host_allowed(host, self.allow_hosts) else f"host not allowed: {host or '?'}"

    def _heed(self, url: str, status: int, retry_after) -> None:
        """What an answer that the browser got says about the pace of its host."""
        host = pace_key(split(url).hostname)
        self.session.limiter.heed(host, status, retry_after)
        if status in THROTTLE_CODES:
            self._slow_down(host)

    def _follow(self, url, accept_types, read_body, method, limit, skip_target, helper) -> FetchResult:
        """helper: a request beside the work of the run; what it reads is not content."""
        res = FetchResult(url=url)
        # one spelling from here on: what the checks see is what goes out
        current = first = absolute("", url)
        t0 = time.monotonic()
        cuts = 0                     # times the connection broke in the middle of the body
        signals = not helper and bool(self.purpose or self.read_usage)
        while len(res.redirects) <= self.max_redirects:
            why, count = self._refusal(method, current)
            if why:
                if count:
                    self._inc(count)
                if count == "robotsBlocked" and origin_of(current) != origin_of(first):
                    # say whose robots.txt it was: after a redirect to another site (a shop
                    # moved to a social profile) it is not the start site's own rule
                    why = f"{why} of {origin_of(current)} after a redirect from {url}"
                # what could not be found out is a failure to retry later, not a refusal
                res.final_url, res.error, res.blocked = current, why, count not in ("", "unreached", "robotsUnread")
                return res
            extra = (conditional_headers(self.validators.get(url))
                     if method == "GET" and current == first and self.validators and not self.purpose
                     else None)       # a 304 has no body, and so no signals of the page itself
            resp, err = self._request(method, current, extra or None)
            if resp is None:
                res.final_url, res.error = current, err
                res.blocked = err.startswith("ssrf:")
                if not res.blocked and err not in (NOT_KEPT, INVALID):
                    self._inc("unreached")
                if self.archive is not None:
                    self.archive.note(current, "error", {"error": err})
                return res
            self._inc("answered")
            asked = current              # a redirect moves current on before `finally` runs
            again = False
            kept = drawn = None          # the body as served, once it may be archived; what came of it in the browser
            try:
                res.status = resp.status_code
                res.final_url = current
                if resp.status_code in REDIRECT_CODES and resp.headers.get("Location"):
                    nxt = redirect_target(current, resp.headers["Location"])
                    res.redirects.append({"url": current, "status": resp.status_code,
                                          "location": nxt[:MAX_ADDRESS]})
                    if not nxt or unusable(nxt) == INVALID:
                        res.error = f"redirect to an {INVALID}"
                        return res
                    if skip_target is not None and skip_target(nxt):
                        res.final_url, res.duplicate = nxt, True
                        res.error = "duplicate: redirects to a page already crawled"
                        self._inc("duplicates")
                        return res
                    current = nxt
                    continue
                read_head(res, resp)
                if resp.status_code == 304 and extra:
                    res.not_modified, res.content_type = True, ""
                    self._inc("notModified")
                    return res
                if accept_types is not None and res.content_type not in accept_types:
                    res.error = f"content-type: {res.content_type or 'none'}"
                    if resp.status_code >= 400:          # the status is the news, not the type
                        res.error = f"HTTP {resp.status_code} ({res.error})"
                    return res
                if self.replay is not None and resp.note and (read_body and method != "HEAD"):
                    self._inc("bytes", resp.read)
                    self._as_noted(res, resp.note)
                    if self.render and not res.error and self.replay.noted(current, "rendered"):
                        self._draw(res, Drawn(res.text(), note=resp.note), signals)     # it may have led on to another page
                    return res
                if read_body and method != "HEAD":
                    clen = res.headers.get("content-length", "")
                    if clen.isdigit() and int(clen) > limit:
                        res.error = f"too-large: {clen} bytes"
                        return res
                    body, err = self._body(resp, limit)
                    if body is None:
                        if not err.startswith(_CUT) or cuts >= self.max_retries:
                            res.error = err
                            return res
                        # half a page is not a page: ask again, then report this one page
                        again = True
                        self._inc("retries")
                        self._sleep(min(self.max_backoff, self.backoff_base * 2 ** cuts))
                        cuts += 1
                        continue
                    res.body = body
                    signals = signals and res.ok
                    if signals and self._usage_gate(res):
                        return res              # before the browser: no second visit, no screenshot
                    kept = res.body
                    if self.render and not helper and res.ok and res.is_html and self._should_render(res):
                        drawn = Drawn(res.text())
                        if not self._draw(res, drawn, signals):
                            kept = None
                            return res
                    if signals and self.purpose and res.usage.verdict(PURPOSES[self.purpose]) == UNKNOWN:
                        self._inc("usageUnknown")
                return res
            finally:
                let_go(resp)
                if self.archive is not None and not again:
                    self._keep(method, asked, resp, res, kept, drawn)
                res.elapsed_ms = int((time.monotonic() - t0) * 1000)
        res.error = "too-many-redirects"
        return res

    AUTO_PROBE = 3          # "auto": renders per host before deciding whether they help

    def _should_render(self, res) -> bool:
        """True for render=True. For "auto", only pages whose raw HTML looks script-built,
        and a host stops being rendered after AUTO_PROBE renders that added no text."""
        if self.render is not True and self.render != "auto":
            return False
        if self.render is True:
            return True
        if self.replay is not None:             # what the run decided then
            return self.replay.noted(res.final_url, "rendered")
        from .render import needs_render
        host = split(res.final_url or res.url).hostname or ""
        with self._auto_lock:
            tried, helped = self._auto.get(host, (0, 0))
        if tried >= self.AUTO_PROBE and not helped:
            self._inc("renderSkipped")
            return False
        if not needs_render(res.text()):
            self._inc("renderSkipped")
            return False
        return True

    def _draw(self, res, drawn, signals: bool) -> bool:
        """The page as a browser shows it. False: its signals rule it out now."""
        from .visit import draw
        draw(self, res, drawn)
        return not (res.excluded or signals and res.rendered and self._usage_gate(res, drawn.raw))

    def _auto_helped(self, url: str, helped: bool) -> None:
        host = split(url).hostname or ""
        with self._auto_lock:
            tried, before = self._auto.get(host, (0, 0))
            self._auto[host] = (tried + 1, before + helped)

    # -- crawl ------------------------------------------------------------------------
    def crawl(self, start_urls, on_page, *, max_pages: int = 50, max_depth: int = 2,
              same_origin: bool = True, include=None, exclude=None, queue=None,
              enqueue_links: bool = True, concurrency: int = None, dedupe: bool = None,
              accept_types=HTML_TYPES, parse=None):
        """Breadth-first crawl through a (durable) request queue. Returns the number of pages.

        on_page(result, request, doc) is called for every processed request; doc is the
        parsed page (ww_scraper.extract.Page) for successful HTML responses, else None.
        Links are followed only within scope (same origin by default, include/exclude
        globs on the full URL), up to max_depth, and never past max_pages in total.
        concurrency > 1 fetches several pages at once; requests to one host stay spaced
        by the rate limiter, so it only helps when the crawl spans several hosts or the
        interval is short. It changes the speed, not the result: on_page is called for the
        same pages in the same order as with one worker.
        dedupe (default on, see ww_scraper/dedupe.py) skips URLs that lead to a page the
        crawl already has: redirects to it, and variants of it that show the same. They are
        counted in stats["duplicates"], not in max_pages, and never reach on_page. As many
        of them as max_pages (50 at least) are fetched, then the crawl ends.
        accept_types: content types to read (see fetch); only HTML is parsed into doc.
        parse(res) replaces the parser of the pages, res.page().
        Within a run, an exception in on_page costs the page it was called for: it is listed in
        FAILED_REQUESTS and the crawl goes on, unless no page went through before (see
        RunContext.stumbled). Without a run it reaches the caller."""
        from .actor import RunAborted
        from .dedupe import DuplicateGuard, fingerprint

        queue = queue or (self.ctx.queue if self.ctx else MemoryRequestQueue())
        workers = max(1, int(concurrency or self.default_concurrency)) if self.replay is None else 1
        guard = DuplicateGuard() if (self.dedupe if dedupe is None else dedupe) else None
        origins = {origin_of(u) for u in start_urls}
        added: set = set()                      # most links of a page are on the page before as well
        starts = [u.partition("#")[0] for u in start_urls]
        in_run = self.ctx is not None and queue is self.ctx.queue
        if in_run:
            self.ctx.ask_failed_again()
        # a resumed run: what was known before the stop, in the same order
        for page in getattr(queue, "pages", ()):
            if guard is not None:
                guard.register(*page)
            if page[0] in starts:
                origins.add(origin_of(page[1]))
        if guard is not None:
            guard.log = self.log
        for u in starts:
            queue.add(u, depth=0)
        processed = queue.handled_count - queue.duplicates
        most_repeats = max(max_pages, MIN_REPEATS)
        unsure: list = []                       # pages the actor stumbled over before it managed any
        asked: list = []                        # keys of the originals that were put in front of the queue

        def work(req):
            if self.ctx is None:
                return read(req)
            with stoppable(self.ctx.check_stop):        # in a thread of its own: also while a page is read
                return read(req)

        def read(req):
            try:
                res = self.fetch(req["url"], accept_types=accept_types, skip_target=guard.seen if guard else None)
                doc = None
                if res.ok and res.is_html:
                    doc = parse(res) if parse else res.page()
                    self._inc("pages")
                return res, doc
            except Exception as e:                           # what this page holds, nobody has foreseen
                if _hits_every_page(e):
                    raise
                if self.log:
                    self.log.error(f"{req['url']}: {traceback.format_exc()}")
                return FetchResult(url=req["url"], error=f"internal error: {type(e).__name__}"), None

        def known(req) -> bool:
            """Before fetching: the crawl already has the page this URL leads to."""
            if guard is None or not guard.seen(req["url"]):
                return False
            queue.mark_handled(req, duplicate="known")
            self._inc("duplicates")
            return True

        def hand_over(req, res, doc) -> str:
            """on_page(), and what it stumbled over, if this costs only the page."""
            try:
                on_page(res, req, doc)
            except Exception as e:
                if self.ctx is None or _hits_every_page(e) or not self.ctx.stumbled(req["url"], e):
                    raise
                return f"{type(e).__name__}: {e}"
            if self.ctx is not None and res.ok:
                self.ctx.managed = True
            return ""

        def links_of(req, res, doc) -> list:
            depth = req.get("depth", 0) + 1
            if not enqueue_links or depth > max_depth:
                return []
            if doc is not None and not doc.nofollow and not res.nofollow:
                targets = [link["url"].partition("#")[0] for link in doc.links]
            elif res.excluded:
                targets = [u.partition("#")[0] for u in res.follow]
            elif res.not_modified:
                targets = list(self.known_links.get(req["url"], ()))
            else:
                return []
            if len(added) > MAX_ADDED:
                added.clear()
            new = [t for t in dict.fromkeys(targets)
                   if t not in added and self.in_scope(t, origins, same_origin, include, exclude)]
            added.update(new)
            return [{"url": t, "depth": depth} for t in new]

        def original_of(page) -> str:
            """The address this page calls its original, if that waits in the queue and should come next."""
            if guard is None or page is None or not page[2] or not queue.waits(page[2]) or not guard.asks(page[1], page[2]):
                return ""
            asked.append(normalize_url(page[2]))
            return page[2]

        def finish(req, res, doc) -> int:
            """1 for a page, 0 for one the crawl had already."""
            start = req.get("depth", 0) == 0
            if start and res.final_url:
                origins.add(origin_of(res.final_url))
            page = None
            if guard is not None:
                # fetched in parallel with the page it leads to: one worker would have stopped at the redirect
                late = not res.duplicate and any(guard.seen(hop["location"]) for hop in res.redirects)
                if late:
                    self._inc("duplicates")
                if res.duplicate or late:
                    queue.mark_handled(req, duplicate="sent")
                    return 0
            if res.ok and (guard is not None or start):
                original, mark = "", ""
                if guard is not None and doc is not None:
                    original = doc.canonical if len(doc.canonical) <= MAX_ADDRESS else ""
                    mark = fingerprint(doc.title, next(iter(doc.headings.get("h1") or ()), ""), doc.markdown)
                page = [req["url"], res.final_url or "", original, mark, self._left_of(res, doc)]
                if guard is not None and guard.register(*page):
                    self._inc("duplicates")         # it shows nothing new, but it may lead on
                    queue.mark_handled(req, page=page, links=links_of(req, res, doc), duplicate="sent")
                    return 0
            doc = self.admit(res, doc)
            if in_run:
                self.ctx.begin()
            taken = self.ctx.taken if self.ctx is not None else 0
            stumble = hand_over(req, res, doc)
            if in_run and self.ctx.cut:
                queue.reclaim(req)                      # what maxItems left out of it, a resumed run stores
                return 1
            again = may_pass(res.failure) and (self.ctx is None or self.ctx.taken == taken)
            links = links_of(req, res, doc)
            more = {"kept": self.ctx.learned()} if in_run else {}
            if stumble and not self.ctx.managed:
                queue.add_many(links)
                unsure.append((req, stumble, page, more))     # it may be the actor: then a resumed run reads the page again
                return 1
            while unsure and self.ctx.managed:
                before, error, its, noted = unsure.pop(0)
                queue.mark_handled(before, error=error, page=its, **noted)
            queue.mark_handled(req, error=stumble or res.failure, page=page, links=links, again=again,
                               first=original_of(page), **more)
            return 1

        def enough() -> bool:
            if queue.repeats >= most_repeats and self.log:
                self.log.warning(f"stopped: {queue.repeats} addresses led to pages the crawl had already")
            return processed >= max_pages or queue.repeats >= most_repeats

        if workers == 1:
            while not enough():
                if self.ctx is not None:
                    self.ctx.check_abort()
                req = queue.fetch_next()
                if req is None:
                    break
                if known(req):
                    continue
                try:
                    res, doc = work(req)
                except BaseException:            # also a stop: a resumed run reads this page again
                    queue.reclaim(req)
                    raise
                processed += finish(req, res, doc)
            return processed

        # Several requests in flight, never two to one host at the same moment: the rate
        # limiter reserves a slot per host. Pages arrive in any order but are taken in queue
        # order, and only then is it decided what counts: whether the page is a duplicate,
        # which links to follow, how many pages are left. on_page and the queue are only
        # touched here, in the calling thread, so actors need no locking.
        # One host gets at most AHEAD pages per worker ahead of the last one taken: every page
        # fetched too early may turn out to be a duplicate. A slow host therefore does not hold
        # up the others, and a slow page does not hold up its host. The first pages of a host teach
        # which of its addresses are duplicates, so until then it gets one per worker.
        # Once a budget is used up nothing new goes out, but what is on its way is still taken.
        taken: collections.Counter = collections.Counter()      # pages of each host
        waiting: collections.deque = collections.deque()     # [request, future or None, place], in queue order
        left: list = []                                      # of these, what no budget was left for
        places = itertools.count()
        running: set = set()

        def start(entry) -> None:
            entry[1] = pool.submit(work, entry[0])
            running.add(entry[1])

        def fits() -> bool:
            return self.ctx is None or not self.ctx.spent(len(running))

        def take_next(key, place) -> None:
            """What was put in front of the queue comes before all that wait here, as with one worker."""
            entry = next((e for e in waiting if e[0]["unique_key"] == key), None)
            if entry is not None:
                waiting.remove(entry)
            elif queue.waits(key) and not any(e[0]["unique_key"] == key for e in left):
                entry = [queue.fetch_next(), None, place]
            if entry is not None:
                entry[2] = place
                waiting.appendleft(entry)

        scaler = LoadScaler(workers) if self.autoscale else None
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers,
                                                   thread_name_prefix="ww-scraper") as pool:
            try:
                while not enough():
                    if self.ctx is not None:
                        self.ctx.check_stop()
                        if self.ctx.aborted:
                            left += [entry for entry in waiting if entry[1] is None]
                            waiting = collections.deque(entry for entry in waiting if entry[1] is not None)
                            if not waiting or self.ctx.full:
                                self.ctx.check_abort()
                    limit = scaler.current() if scaler else workers
                    if scaler and limit != self.stats.get("concurrency"):
                        self.stats["concurrency"] = limit
                        if self.log:
                            self.log.info(f"autoscale: {limit} of at most {workers} workers")
                    while waiting and not enough() and not (self.ctx is not None and self.ctx.full):
                        req, fut, place = waiting[0]
                        if known(req):                  # also when it was fetched meanwhile
                            waiting.popleft()
                            continue
                        if fut is not None and fut.done():
                            if isinstance(fut.exception(), RunAborted):
                                self.ctx.check_stop()       # when it was not a budget that ended while a browser was busy:
                                left.append(waiting.popleft())      # then the pages behind it still count
                                continue
                            res, doc = fut.result()
                            if not res.duplicate or guard.seen(res.final_url):
                                waiting.popleft()
                                processed += finish(req, res, doc)
                                taken[split(req["url"]).netloc] += 1
                                while asked:
                                    take_next(asked.pop(), place)
                                continue
                            fut = waiting[0][1] = None      # an earlier page showed that it is not one
                        if fut is None and fits():
                            start(waiting[0])
                        break
                    running = {f for f in running if not f.done()}
                    if self.ctx is not None and self.ctx.aborted:
                        if running:
                            concurrent.futures.wait(running, timeout=0.5, return_when=concurrent.futures.FIRST_COMPLETED)
                        continue
                    while processed + len(waiting) < max_pages and len(waiting) < MAX_WAITING:
                        req = queue.fetch_next()
                        if req is None:
                            break
                        waiting.append([req, None, next(places)])
                    held = sum(len(f.result()[0].body) for _, f, _ in waiting
                               if f is not None and f.done() and f.exception() is None)
                    ahead: collections.Counter = collections.Counter()
                    for entry in waiting:
                        if len(running) >= limit or held >= MAX_WAITING_BYTES or not fits():
                            break
                        host = split(entry[0]["url"]).netloc
                        room = limit if guard is not None and taken[host] < NEW_HOST else limit * AHEAD
                        if (entry[1] is None and ahead[host] < room
                                and (guard is None or not guard.seen(entry[0]["url"]))):
                            start(entry)
                        ahead[host] += entry[1] is not None
                    if not waiting:
                        break
                    if waiting[0][1] is not None and not waiting[0][1].done():
                        concurrent.futures.wait(running, timeout=0.5,
                                                return_when=concurrent.futures.FIRST_COMPLETED)
            finally:                                # back to the front of the queue, in order
                for req, fut, _ in sorted([*left, *waiting], key=lambda entry: -entry[2]):
                    if fut is not None:
                        fut.cancel()
                    queue.reclaim(req)
        return processed

    @staticmethod
    def in_scope(url, origins, same_origin=True, include=None, exclude=None) -> bool:
        p = split(url)
        if p.scheme not in ("http", "https"):
            return False
        if p.path.lower().endswith(_SKIP_EXT):
            return False
        if same_origin and origin_of(url) not in origins:
            return False
        if include and not any(fnmatch.fnmatchcase(url, g) for g in include):
            return False
        if exclude and any(fnmatch.fnmatchcase(url, g) for g in exclude):
            return False
        return True
