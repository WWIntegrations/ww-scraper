"""Compliance primitives: User-Agent, host allowlist, SSRF guard, robots.txt, rate limit,
Retry-After parsing and PII redaction.

ww-scraper never evades access controls. These helpers put that stance in code: a request
that is not clearly permitted is refused, never disguised.
"""
from __future__ import annotations

import contextlib
import email.utils
import functools
import http.client
import http.cookiejar
import io
import ipaddress
import os
import queue
import re
import socket
import threading
import time

import requests
import requests.adapters
from urllib3.exceptions import HTTPError
from urllib3.util import Timeout

from ._version import __version__
from .address import absolute, redirect_target, split, unusable, visible
from .pii import EMAIL_MASK, PHONE_MASK, find_addresses, redact_obj, redact_pii  # noqa: F401 - they were here before 2.0
from .robots import RobotsRules

_CONTACT = os.environ.get("WW_SCRAPER_CONTACT", "https://github.com/WWIntegrations/ww-scraper")
USER_AGENT = f"ww-scraper/{__version__} (+{_CONTACT}) python-requests"
ROBOTS_TOKEN = "ww-scraper"

TIMEOUT = 30
MAX_BYTES = 15 * 1024 * 1024
ANSWER_SECS = 300.0             # for one whole answer, when a request sets no total of its own
MAX_WORKERS = 16
# of an answer that nobody reads, so much is read all the same, for the sake of the connection
SCRAP, SCRAP_SECS = 16 * 1024, 1.0
MAX_HEAD = 1024 * 1024          # bytes before the body of an answer: its headers, and "100 Continue" before them
MAX_ANSWER = 64 * 1024 * 1024   # bytes of a body that is read without a limit of its own
MAX_COOKIE, MAX_COOKIES = 4096, 100     # characters of one cookie, cookies of one host
DNS_SECS = 20.0

# Floor for the per-host interval of crawler-style fetches. It can only be lowered for
# loopback hosts, and only when the explicit test switch (allow_loopback) is on.
MIN_INTERVAL_FLOOR = 0.5
MAX_CRAWL_DELAY = 30.0
MAX_WAIT = 30.0                 # the longest pause (Retry-After) that is waited for

_REDIRECT_CODES = (301, 302, 303, 307, 308)
# "not now": an answer about the moment. For a robots.txt it does not mean that there is none
NOT_NOW = (408, 425, 429, 500, 502, 503, 504)
_ASKS_FOR_A_PAUSE = (*NOT_NOW, 403)     # with Retry-After; GitHub, for one, says 403 to who asks too often
_BOMS = ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def by_bom(raw: bytes):
    """The text of a file that names its encoding with a byte order mark; None for any other."""
    return next((raw[len(bom):].decode(name, "replace") for bom, name in _BOMS if raw.startswith(bom)), None)


def make_session(min_interval: float = 1.0, allow_loopback: bool = False) -> requests.Session:
    """Polite session: sets the ww-scraper UA, enforces a per-host minimum interval between
    requests, so a run never overloads a source (the 'server stability' rule), and connects to
    public addresses only. See PoliteSession below."""
    return PoliteSession(min_interval, allow_loopback)


def host_list(names):
    """A list of allowed hosts in one spelling, or None: every host. An empty list allows none; an empty name
    in it, such as a shell variable that was never set, is an error, not a way to allow them all."""
    if names is None:
        return None
    hosts = [str(name).strip().lower().strip(".") for name in ([names] if isinstance(names, str) else names)]
    if "" in hosts:
        raise ValueError("an allowed host is empty")
    return frozenset(hosts)


def host_allowed(host: str, allowlist) -> bool:
    """True if host equals, or is a subdomain of, an allowlisted host."""
    host = (host or "").lower().strip(".")
    return any(host == a or host.endswith("." + a) for a in allowlist)


def is_public_address(host: str) -> bool:
    """False for unresolvable or private/loopback/link-local/reserved hosts (SSRF guard)."""
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, ValueError):
        return False
    for *_, sockaddr in infos:
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            return False
        if ip_blocked(ip):
            return False
    return True


def _ip(host: str):
    """The address, for a host that is written as one; None for a name."""
    try:
        return ipaddress.ip_address((host or "").strip("[]"))
    except ValueError:
        return None


@functools.lru_cache(1024)
def pace_key(host: str) -> str:
    """One spelling for all that mean the same host: the pace belongs to the host, not to how a link writes it."""
    host = (host or "").lower().rstrip(".")
    return host if (ip := _ip(host)) is None else str(ip)


def is_loopback_host(host: str) -> bool:
    """True only for literal loopback IPs (127.0.0.0/8, ::1). Names such as 'localhost'
    are deliberately not accepted, so the test switch cannot be steered through DNS."""
    h = (host or "").strip("[]").lower()
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    # canonical forms only: 127.0.0.0/8 or ::1 (no IPv4-mapped / embedded variants)
    return (ip.version == 4 and ip.is_loopback) or ip == ipaddress.IPv6Address("::1")


_NAT64_WKP = ipaddress.ip_network("64:ff9b::/96")      # RFC 6052 well-known prefix
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")  # RFC 8215 local-use prefix


def _embedded_ipv4(ip) -> list:
    """IPv4 addresses carried inside an IPv6 address (IPv4-compatible ::/96, mapped,
    translated ::ffff:0:0:0/96, 6to4, Teredo server and client, NAT64 /96 and /48)."""
    if ip.version != 6:
        return []
    out = []
    n = int(ip)
    if n >> 32 == 0 and n > 1:                 # ::/96 IPv4-compatible (deprecated)
        out.append(ipaddress.IPv4Address(n & 0xFFFFFFFF))
    if n >> 32 == 0xFFFF0000:                  # ::ffff:0:0:0/96 IPv4-translated (RFC 2765)
        out.append(ipaddress.IPv4Address(n & 0xFFFFFFFF))
    if ip.ipv4_mapped is not None:
        out.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        out.append(ip.sixtofour)
    if ip.teredo is not None:
        out.extend(ip.teredo)
    if ip in _NAT64_WKP:
        out.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    elif ip in _NAT64_LOCAL:
        b = ip.packed  # RFC 6052 /48 layout: IPv4 in bytes 6-7 and 9-10 (byte 8 is "u")
        out.append(ipaddress.IPv4Address(b[6:8] + b[9:11]))
    return out


def ip_blocked(ip, allow_loopback: bool = False) -> bool:
    """True if ip (or any IPv4 embedded in it) is not globally routable unicast.
    Loopback passes only with the explicit allow_loopback test switch."""
    if allow_loopback and ip == ipaddress.IPv6Address("::1"):
        return False
    for a in [ip, *_embedded_ipv4(ip)]:
        if allow_loopback and a.is_loopback:
            continue
        # is_global alone is not trusted: its tables differ between Python versions
        if (not a.is_global or a.is_multicast or a.is_reserved or a.is_private or a.is_link_local
                or a.is_unspecified or a.is_loopback or getattr(a, "is_site_local", False)):
            return True
    return False


class SSRFBlocked(Exception):
    """Raised by the pinned connection layer when a host resolves to a refused address.
    Deliberately not an OSError, so urllib3/requests do not wrap it into a retryable
    connection error."""


def _look_up(host: str, check) -> list:
    """getaddrinfo, which takes as long as it likes. So another thread asks, and nobody waits for it once
    check raises, or after DNS_SECS."""
    def ask():
        try:
            found.put((socket.getaddrinfo(host, None, type=socket.SOCK_STREAM), None))
        except Exception as e:  # noqa: BLE001 - raised below, where somebody waits for it
            found.put((None, e))

    found = queue.SimpleQueue()
    threading.Thread(target=ask, daemon=True, name="ww-scraper-dns").start()
    until = time.monotonic() + DNS_SECS
    while time.monotonic() < until:
        with contextlib.suppress(queue.Empty):
            infos, error = found.get(timeout=0.2)
            if error is not None:
                raise error
            return infos
        check()
    raise TimeoutError("no answer from DNS")


def resolve_validated(host: str, allow_loopback: bool = False, check=None) -> list:
    """Resolve host ONCE and validate EVERY address. Returns the validated IP strings or
    raises SSRFBlocked. Loopback is admitted only when host itself is a literal loopback
    IP and the explicit test switch is on. check: raises when nobody waits for the answer any more."""
    h = (host or "").strip("[]").rstrip(".").lower()
    if not h:
        raise SSRFBlocked("no host")
    try:
        infos = (_look_up(h, check) if check is not None and _ip(h) is None
                 else socket.getaddrinfo(h, None, type=socket.SOCK_STREAM))
    except (OSError, ValueError):               # ValueError: a label is empty or too long
        raise SSRFBlocked("unresolvable host") from None
    addrs = []
    for *_, sockaddr in infos:
        a = sockaddr[0].split("%")[0]
        if a not in addrs:
            addrs.append(a)
    if not addrs:
        raise SSRFBlocked("unresolvable host")
    loop_ok = allow_loopback and is_loopback_host(h)
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            raise SSRFBlocked("invalid address") from None
        if ip_blocked(ip, allow_loopback=loop_ok):
            raise SSRFBlocked("non-public address (SSRF guard)")
    return addrs


def check_target(url: str, allow_loopback: bool = False, check=None):
    """Return None if url may be fetched, else a short reason string.

    Checks the address itself (address.unusable) and the SSRF guard (one resolution, every
    address validated). This is the early, cheap check; the binding check happens again
    at connect time in PinnedAdapter, which connects only to the validated IP. check: see
    resolve_validated."""
    reason = unusable(url)
    if reason:
        return reason
    try:
        resolve_validated(split(url).hostname, allow_loopback, check)
    except SSRFBlocked as e:
        return str(e)
    return None


# --- DNS-rebinding-safe connections ----------------------------------------------------
# The host is resolved once at connect time, every address is validated, the socket is
# opened to that validated IP (Host header and TLS SNI stay the original name), and the
# peer address is checked again after connecting. Each redirect hop is a new request and
# goes through the same path, so a resolver that changes its answer between the early
# check and the connection cannot steer ww-scraper into a private network.
#
# Time is bounded here as well. The timeout of a socket starts again with every byte, so a
# server that sends one now and then would hold a run for ever, before or after its headers.
# So is what comes in: headers may have no end either, before the body or behind it, and a
# compressed body can go on without saying anything.

class TooSlow(TimeoutError):
    """The whole answer was not there in time, although some of it kept coming."""


class TooMuch(OSError):
    """More came over the connection than the answer may hold."""


def _reasons(e):
    while e is not None:
        yield e
        e = e.__cause__ or e.__context__


def too_slow(e) -> bool:
    """Whether a requests exception goes back to TooSlow."""
    return any(isinstance(why, TooSlow) for why in _reasons(e))


def too_much(e) -> bool:
    """The same for TooMuch, and for what http.client itself does not read: 100 headers, a line of more than 64 KB and,
    in the newer versions of every Python, 100 times "100 Continue". It has no name of its own for the first and the last."""
    return any(isinstance(why, (TooMuch, http.client.LineTooLong)) or type(why) is http.client.HTTPException
               for why in _reasons(e))


class _Answer(io.RawIOBase):
    """The socket as http.client reads an answer from it: until a point in time, no more than `most` bytes, and
    only as long as somebody waits for it (check raises when the run was stopped)."""

    def __init__(self, sock, secs: float, until: float, check):
        self._sock, self._secs, self._until, self._check = sock, secs, until, check
        self.received, self.most = 0, MAX_HEAD
        self.opened, self.content = False, 0                 # does somebody read the body, and how much was that
        self.count = None                                    # who wants to know, until told
        self._quiet = sock.gettimeout()
        self._file = sock.makefile("rb", buffering=0)        # keeps the socket open to the end of the body

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def hurry(self, secs: float) -> None:
        self._until = min(self._until, time.monotonic() + secs)

    @property
    def weight(self) -> int:
        """What the answer is for a budget of bytes: its content, or all that came when that was clearly more."""
        return max(self.content, self.received - SCRAP)

    def settle(self) -> None:
        """Nothing more is read of it."""
        count, self.count = self.count, None
        if count is not None:
            count("bytes", self.weight)

    def readinto(self, buffer):
        quiet = self._until if self._quiet is None else time.monotonic() + self._quiet
        while True:
            self._check()
            now = time.monotonic()
            if now >= self._until:
                raise TooSlow(f"answer not complete after {self._secs:.0f} s")
            if now >= quiet:
                raise TimeoutError("timed out")
            self._sock.settimeout(min(0.2, max(0.001, min(self._until, quiet) - now)))
            with contextlib.suppress(TimeoutError):
                n = self._sock.recv_into(buffer)
                self.received += n
                if self.received > self.most:
                    raise TooMuch(f"more than {self.most} bytes")
                return n

    def close(self):
        if not self.closed:
            with contextlib.suppress(OSError):
                self._sock.settimeout(self._quiet)           # the connection may be used again
            self._file.close()
        super().close()


def _pinned_classes(allow_loopback: bool, check, left, now):
    """check: raises when the run was stopped. left: seconds the run still has, None without a limit.
    now: secs and until of the request that this thread sends, and the answer to it."""
    from urllib3.connection import HTTPConnection, HTTPSConnection
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
    from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
    from urllib3.util import connection as u3conn

    def _new_conn(self):
        addrs = resolve_validated(self._dns_host, allow_loopback, check)
        patience = min((s for s in (self.timeout, left()) if s is not None), default=None)
        until = None if patience is None else time.monotonic() + patience
        last = None
        for rest in range(len(addrs), 0, -1):
            check()
            ip = addrs[-rest]
            # one dead address must not use up the time of the others
            secs = None if until is None else (until - time.monotonic()) / min(rest, 2)
            if secs is not None and secs <= 0:
                break
            try:
                sock = u3conn.create_connection((ip, self.port), secs,
                                                source_address=self.source_address,
                                                socket_options=self.socket_options)
            except OSError as e:
                last = e
                continue
            peer = sock.getpeername()[0].split("%")[0]
            if peer != ip:
                sock.close()
                raise SSRFBlocked("peer address differs from validated address")
            sock.settimeout(patience and max(0.001, patience))        # also for the TLS handshake
            return sock
        if isinstance(last, TimeoutError):
            raise ConnectTimeoutError(self, f"Connection to {self.host} timed out.")
        raise NewConnectionError(self, f"Failed to establish a new connection: {last}")

    def response_class(self, sock, *args, **kwargs):
        now.answer = _Answer(sock, now.secs, now.until, check)
        return http.client.HTTPResponse(now.answer, *args, **kwargs)

    class PinnedHTTPConnection(HTTPConnection):
        pass

    class PinnedHTTPSConnection(HTTPSConnection):
        pass

    for cls in (PinnedHTTPConnection, PinnedHTTPSConnection):
        cls._new_conn, cls.response_class = _new_conn, response_class

    class PinnedHTTPPool(HTTPConnectionPool):
        ConnectionCls = PinnedHTTPConnection

    class PinnedHTTPSPool(HTTPSConnectionPool):
        ConnectionCls = PinnedHTTPSConnection

    return PinnedHTTPPool, PinnedHTTPSPool


class PinnedAdapter(requests.adapters.HTTPAdapter):
    """requests adapter whose connections go only to resolved-and-validated IPs, and which gives an
    answer ANSWER_SECS altogether, or the total of the Timeout that a request brings. limiter: its
    check ends an answer that nobody waits for any more, its left says how long the run may still take,
    and its count is told of every request that goes out and of the bytes that come back."""

    def __init__(self, allow_loopback: bool = False, limiter=None, **kw):
        def check():
            if limiter is not None and limiter.check is not None:
                limiter.check()

        def left():
            return limiter.left() if limiter is not None and limiter.left is not None else None
        self._limiter = limiter
        self._now = threading.local()
        self._pools = _pinned_classes(bool(allow_loopback), check, left, self._now)
        # as many connections as a crawl has workers, whether they ask one host or many
        super().__init__(**{"pool_connections": 2 * MAX_WORKERS, "pool_maxsize": MAX_WORKERS, **kw})

    def send(self, request, stream=False, timeout=None, *args, **kw):
        self._now.secs = getattr(timeout, "total", None) or ANSWER_SECS
        self._now.until = time.monotonic() + self._now.secs
        self._now.answer = None
        count = self._limiter.count if self._limiter is not None else None
        if count is not None:
            count("requests", 1)
        try:
            resp = super().send(request, stream, timeout, *args, **kw)
        except BaseException:
            if (answer := self._now.answer) is not None:
                answer.count = count
                answer.settle()
            raise
        resp.answer = self._now.answer
        resp.answer.count, resp.answer.most = count, resp.answer.received + MAX_ANSWER
        return resp

    def cert_verify(self, *args, **kw):
        try:
            super().cert_verify(*args, **kw)
        except OSError as e:             # no such file, which costs every https page
            raise requests.exceptions.SSLError(e) from None

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": self._pools[0],
                                                   "https": self._pools[1]}


def pieces(resp, size: int, limit: int):
    """The body as it comes in, for somebody who takes at most `limit` bytes of it. What is not the body (the
    frames of its chunks, headers behind it, blocks that hold nothing) may be as much again."""
    answer = getattr(resp, "answer", None)          # one from an archive has none
    if answer is not None:
        answer.opened, answer.most = True, answer.received + 2 * limit + MAX_HEAD
    for piece in resp.iter_content(size):
        if answer is not None:
            answer.content += len(piece)
        yield piece


def let_go(resp) -> None:
    """Close an answer. One that nobody has read (a redirect, a refusal, a type nobody asked for) is read
    first when it is short: the next request can then use the same connection, and a new one costs the
    server more than these bytes. What is long, or slow to come, is not waited for, and after HEAD the
    connection ends: some servers send a body all the same, and it would pass for the next answer."""
    answer = getattr(resp, "answer", None)
    try:
        if (answer is not None and not answer.opened and resp.request.method != "HEAD"
                and (resp.raw.length_remaining or 0) <= SCRAP):
            answer.hurry(SCRAP_SECS)
            resp.raw.read(SCRAP, decode_content=False)
    except (HTTPError, OSError, http.client.HTTPException):
        pass
    finally:
        resp.close()
        if answer is not None:
            answer.settle()


def pin_session(session, allow_loopback: bool = False):
    """Mount PinnedAdapter for http(s) and ignore environment proxies (a proxy would do
    its own DNS resolution and void the pinning). Returns the session."""
    adapter = PinnedAdapter(allow_loopback, getattr(session, "limiter", None))
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.trust_env = False
    return session


_robots = None


def robots_ok(url: str, user_agent: str = USER_AGENT) -> bool:
    """True only if the host's robots.txt allows user_agent to fetch url. (Kept for v0.1; it asks
    a RobotsCache of its own, so a robots.txt that cannot be read allows nothing.)"""
    global _robots
    if _robots is None:
        _robots = RobotsCache(make_session())
    url = absolute("", url)
    return not unusable(url) and _robots.get(url).allowed(url, user_agent)


def origin_of(url: str) -> str:
    p = split(absolute("", url))
    return f"{p.scheme}://{p.netloc}".lower()


_TLS_CAUSES = (("hostname mismatch", "certificate is for another host name"),
               ("doesn't match", "certificate is for another host name"),
               ("certificate has expired", "certificate has expired"),
               ("self-signed", "self-signed certificate"),
               ("self signed", "self-signed certificate"),
               ("unable to get local issuer", "incomplete certificate chain"),
               ("wrong version number", "no TLS on this port"),
               ("ca certificate bundle", "the list of certificates this computer trusts cannot be read, see ww-scraper doctor"))


def network_reason(e: Exception) -> str:
    """Short cause of a requests exception, with the TLS cause when there is one: a
    certificate issued for the hosting company instead of the site is an audit finding."""
    name = type(e).__name__
    if isinstance(e, (HostPaused, HostRefused)):
        return str(e)
    if too_slow(e):
        return "Timeout: some of the answer kept coming, but not all of it in time"
    if too_much(e):
        return "TooMuch: more came than the answer may hold"
    if isinstance(e, requests.exceptions.SSLError):
        text = str(e).lower()
        for needle, cause in _TLS_CAUSES:
            if needle in text:
                return f"{name}: {cause}"
    return name


class RobotsEntry:
    """Parsed robots.txt for one origin.

    status: ok | missing | denied | unreachable | network-error. network-error means the
    file could not be read at all (timeout, refused connection, DNS); it is not a refusal
    by the site, it carries the cause in reason and it expires so a later request asks again.
    """

    requests = 1                     # how many it took to read the file, redirects and repeats included
    bytes = 0                        # what they brought

    def __init__(self, status: str, parser=None, http_status: int = 0, reason: str = "",
                 server: str = "", text: str = ""):
        self.server = server
        self.text = text             # the file as read, for the archive: gone once that has it
        self.size = len(text)
        self.status = status
        self.parser = parser
        self.http_status = http_status
        self.reason = reason
        self.passing = status == "network-error" or http_status in NOT_NOW     # worth asking again later
        self.created = time.monotonic()

    def allowed(self, url: str, user_agent: str = USER_AGENT) -> bool:
        if self.status == "missing":
            return True
        if self.status in ("denied", "unreachable", "network-error") or self.parser is None:
            return False
        return self.parser.can_fetch(user_agent, url)

    @property
    def sitemaps(self) -> list:
        if self.parser is None:
            return []
        return [visible(url) for url in self.parser.site_maps() or []]

    def crawl_delay(self, user_agent: str = ROBOTS_TOKEN):
        if self.parser is None:
            return None
        try:
            d = self.parser.crawl_delay(user_agent)
        except Exception:
            return None
        return float(d) if d is not None else None


class RobotsCache:
    """robots.txt per origin, fetched once with the honest ww-scraper UA through the given
    (polite) session. Every hop of the robots.txt fetch passes the SSRF check.

    Interpretation (conservative): 2xx -> rules apply; 401/403/451 -> everything disallowed;
    5xx, and 408, 425 and 429, which say "not now" -> host treated as unavailable (disallowed);
    other 4xx -> no robots.txt, everything allowed. "Not now" and a network error (timeout,
    refused connection, DNS) are retried twice with backoff, or after the pause the host asks
    for, and asked again after network_ttl seconds when the run still needs the host. A network
    error that persists is reported as a failure, not as a robots.txt refusal ("network-error").
    When it is not clearly permitted, ww-scraper does not fetch.

    Of a longer file the first max_bytes are read (RFC 9309 asks for at least 500 KiB), whole
    lines only. The rules of the files read last are remembered, up to max_held bytes of files.
    allow_hosts: no other host is asked, not even when a robots.txt redirects there."""

    # a robots.txt that could not be read for a reason of the moment is tried again: up to
    # network_retries more times right away (with backoff), then again after network_ttl
    network_retries = 2
    network_backoff = 1.0
    network_ttl = 60.0
    max_held = 16 * 1024 * 1024

    def __init__(self, session, allow_loopback: bool = False, timeout: float = 15,
                 max_bytes: int = 512 * 1024, on_fetch=None, on_entry=None, source=None, allow_hosts=None):
        self.session = session
        self.limiter = getattr(session, "limiter", None)
        self.allow_loopback = allow_loopback
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.on_fetch = on_fetch  # callback(origin) before the robots.txt request
        self.on_entry = on_entry  # callback(origin, RobotsEntry) once the answer is known
        self.source = source      # origin -> RobotsEntry instead of the network (a replay)
        self.allow_hosts = allow_hosts
        self._held = 0
        self._cache: dict = {}
        self._fetching: dict = {}
        self._lock = threading.Lock()

    def get(self, url: str) -> RobotsEntry:
        origin = origin_of(url)
        with self._lock:
            entry = self._cache.get(origin)
            gate = self._fetching.setdefault(origin, threading.Lock())
        if entry is None or self._expired(entry):
            with gate:                      # concurrent crawls: one robots.txt request per origin
                with self._lock:
                    entry = self._cache.get(origin)
                if entry is None or self._expired(entry):
                    entry = self.source(origin) if self.source else self._fetch(origin)
                    self._remember(origin, entry)
                    if self.on_entry:
                        self.on_entry(origin, entry)
                    entry.text = ""
        return entry

    def _remember(self, origin: str, entry: RobotsEntry) -> None:
        with self._lock:
            old = self._cache.pop(origin, None)
            self._cache[origin] = entry
            self._held += entry.size - (old.size if old else 0)
            while self._held > self.max_held and len(self._cache) > 1:
                self._held -= self._cache.pop(next(iter(self._cache))).size

    def _expired(self, entry: RobotsEntry) -> bool:
        return entry.passing and time.monotonic() - entry.created >= self.network_ttl

    def known(self, url: str):
        """The robots.txt of its host as it was read, None when it was not. Nothing is asked for."""
        with self._lock:
            return self._cache.get(origin_of(url))

    def forbids(self, url: str) -> bool:
        """By a robots.txt that was read already."""
        entry = self.known(url)
        return entry is not None and entry.status != "network-error" and not entry.allowed(url)

    def allowed(self, url: str):
        """(allowed: bool, reason: str)."""
        entry = self.get(url)
        if entry.allowed(url):
            return True, ""
        if entry.status == "ok":
            return False, "disallowed by robots.txt"
        if entry.status == "network-error":
            return False, f"robots.txt not read: {entry.reason} (network error, not a refusal)"
        detail = f"HTTP {entry.http_status}" if entry.http_status else (entry.reason or "no answer")
        if entry.status == "denied":
            # RFC 9309 lets a crawler fetch after a 4xx; ww-scraper does not after 401, 403 and 451,
            # which is usually a bot filter in front of the site, not the owner's robots.txt
            via = f", server: {entry.server}" if entry.server else ""
            what = ("withheld for legal reasons" if entry.http_status == 451 else
                    "usually a bot filter, not a robots.txt rule")
            return False, f"robots.txt answered {detail}{via}: {what}; ww-scraper reads it as no permission"
        return False, f"robots.txt {entry.status} ({detail})"

    def _fetch(self, origin: str) -> RobotsEntry:
        answers: list = []
        for i in range(self.network_retries + 1):
            if i:
                (self.limiter.nap if self.limiter else time.sleep)(self.network_backoff * 2 ** (i - 1))
            entry, host = self._fetch_once(origin, answers)
            if not entry.passing or self.limiter is not None and self.limiter.paused(host):
                break
        entry.requests, entry.bytes = len(answers), sum(answers)
        return entry

    def _fetch_once(self, origin: str, answers: list) -> tuple:
        """(RobotsEntry, the host that gave this answer). answers: gets the bytes of each."""
        current = origin + "/robots.txt"
        if self.on_fetch:
            self.on_fetch(origin)
        for _ in range(5):
            host = split(current).hostname or ""
            answer = self._ask(current, host, answers)
            if isinstance(answer, RobotsEntry):
                return answer, host
            current = answer
        return RobotsEntry("unreachable", reason="too many redirects"), host

    def _ask(self, current: str, host: str, answers: list):
        """The RobotsEntry, or the address that a redirect leads to."""
        if self.allow_hosts is not None and not host_allowed(host, self.allow_hosts):
            return RobotsEntry("unreachable", reason=f"host not allowed: {host or '?'}")
        blocked = check_target(current, self.allow_loopback, self.limiter and self.limiter.check)
        if blocked == "unresolvable host":
            return RobotsEntry("network-error", reason="DNS: unresolvable host")
        if blocked:
            return RobotsEntry("unreachable", reason=blocked)
        try:
            resp = self.session.get(current, stream=True, allow_redirects=False,
                                    timeout=Timeout(2 * self.timeout, self.timeout, self.timeout))
        except SSRFBlocked as e:
            if str(e) == "unresolvable host":
                return RobotsEntry("network-error", reason="DNS: unresolvable host")
            return RobotsEntry("unreachable", reason=str(e))
        except HostPaused as e:
            entry = RobotsEntry("unreachable", reason=str(e))
            entry.passing = True
            return entry
        except requests.RequestException as e:
            answers.append(0)
            return RobotsEntry("unreachable" if too_much(e) else "network-error", reason=network_reason(e))
        try:
            code = resp.status_code
            if code in _REDIRECT_CODES and resp.headers.get("Location"):
                return redirect_target(current, resp.headers["Location"])
            if code in (401, 403, 451):
                return RobotsEntry("denied", http_status=code,
                                   server=re.sub(r"[^\x20-\x7e]", "?", resp.headers.get("server") or "")[:60])
            if 400 <= code < 500 and code not in NOT_NOW:
                return RobotsEntry("missing", http_status=code)
            if code < 200 or code >= 300:
                return RobotsEntry("unreachable", http_status=code)
            raw = _read_capped(resp, self.max_bytes)
        except requests.RequestException as e:      # half of the rules are not the rules
            return RobotsEntry("unreachable" if too_much(e) else "network-error", reason=network_reason(e))
        finally:
            let_go(resp)
            answers.append(resp.answer.weight)
        text = by_bom(raw)
        if text is None:                            # without the zero bytes UTF-16 is readable all the same
            text = raw.replace(b"\0", b"").decode("utf-8", "replace")
        if len(raw) >= self.max_bytes:              # the last line is cut, and may now allow more than it did
            text = text[:max(text.rfind("\n"), text.rfind("\r")) + 1]
        return RobotsEntry("ok", RobotsRules(text), code, text=text)


def _read_capped(resp, max_bytes: int) -> bytes:
    """Read a streamed body up to max_bytes (the rest is dropped)."""
    out = bytearray()
    for chunk in pieces(resp, 64 * 1024, max_bytes):
        out += chunk
        if len(out) >= max_bytes:
            return bytes(out[:max_bytes])
    return bytes(out)


def parse_retry_after(value):
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP-date), or None."""
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return min(float(value[:20]), 365 * 86400.0)
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    return max(0.0, dt.timestamp() - time.time())


# host -> when its last request went out, or will. One table for the process: runs that read the
# same host at the same time keep one pace together, not one each.
_SLOTS: dict = {}
_SLOTS_LOCK = threading.Lock()
MAX_SLOTS = 10_000              # above this, hosts not called for SLOT_AGE seconds are forgotten
SLOT_AGE = 600.0
# host -> (until when it wants no request, what it said): the pauses that nobody waits for
_PAUSES: dict = {}


class HostRefused(requests.RequestException):
    """The run may ask certain hosts only (allow_hosts), and this is none of them."""


class HostPaused(requests.RequestException):
    """The host asked for a pause that is too long to wait for. Until it is over, nothing is sent to it."""


class RateLimiter:
    """Enforce a minimum interval between requests to the same host (politeness).

    The interval belongs to the limiter and can be raised per host (e.g. from robots.txt
    Crawl-delay); the slots belong to the host and are shared by every limiter of the process.
    Slots are reserved under the lock and the sleep happens outside it, so one slow host never
    blocks requests to another.

    check: called before a slot is taken and while waiting. What it raises ends the wait, and
    the slot is given back when nobody has queued up behind it.
    before: called once, before each request.
    left(): how many seconds the run may still take, None for no limit.
    count(name, n): told of the "requests" as they go out and of the "bytes" of their answers.
    patience: a host that asks for a longer pause than this is not waited for (see hold)."""

    def __init__(self, min_interval: float = 1.0, check=None):
        self.min_interval = min_interval
        self.check = check
        self.before = self.left = self.count = None
        self.patience = MAX_WAIT
        self._intervals: dict = {}

    def set_interval(self, host: str, seconds: float) -> None:
        self._intervals[pace_key(host)] = max(0.0, float(seconds))

    def interval(self, host: str) -> float:
        return self._intervals.get(pace_key(host), self.min_interval)

    def paused(self, host: str) -> str:
        """Why nothing may go to this host now, "" when it may."""
        until, why = _PAUSES.get(pace_key(host), (0.0, ""))
        return why if time.monotonic() < until else ""

    def wait(self, host: str) -> None:
        for ask in (self.check, self.before):
            if ask is not None:
                ask()
        if why := self.paused(host):
            raise HostPaused(why)
        host = pace_key(host)
        with _SLOTS_LOCK:
            now = time.monotonic()
            last = _SLOTS.get(host)
            start = now if last is None else max(now, last + self.interval(host))
            if last is None and len(_SLOTS) >= MAX_SLOTS:
                for old in [h for h, at in _SLOTS.items() if at < now - SLOT_AGE]:
                    del _SLOTS[old]
            _SLOTS[host] = start
        try:
            self.nap(start - now)
        except BaseException:
            with _SLOTS_LOCK:
                if _SLOTS.get(host) == start:
                    _SLOTS[host] = last
            raise

    def hold(self, host: str, seconds: float, said: str = "") -> None:
        """The host asked for a pause: no run of this process calls it before that is over. A pause longer
        than `patience` is not waited for: wait() then raises HostPaused at once, with what the host said."""
        host = pace_key(host)
        with _SLOTS_LOCK:
            now = time.monotonic()
            if seconds > self.patience:
                if len(_PAUSES) >= MAX_SLOTS:
                    for old in [h for h, (until, _) in _PAUSES.items() if until < now]:
                        del _PAUSES[old]
                _PAUSES[host] = (now + seconds, f"{said or 'busy'}: {host} asked for a pause of {seconds:.0f} s")
            else:
                free = now + seconds - self.interval(host)
                _SLOTS[host] = max(free, _SLOTS.get(host, free))

    def heed(self, host: str, status: int, retry_after) -> None:
        """Take a pause when this answer of the host asks for one."""
        if status in _ASKS_FOR_A_PAUSE and (pause := parse_retry_after(retry_after)):
            self.hold(host, pause, f"HTTP {status}")

    def nap(self, seconds: float) -> None:
        """Sleep, unless check raises meanwhile."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if self.check is not None:
                self.check()
                left = min(0.2, left)
            time.sleep(left)


class _OwnCookies(http.cookiejar.DefaultCookiePolicy):
    """A cookie goes back to the host that set it and, when it asks for more, to the hosts below that one. A list
    of the endings that many sites share (co.uk, github.io) would allow more, and this program has none."""

    def __init__(self):
        super().__init__(strict_ns_domain=self.DomainStrictNonDomain)
        self._names: dict = {}       # host -> the cookies it has set

    def set_ok(self, cookie, request):
        text = f"{cookie.name}{cookie.value}{cookie.path}"
        if len(text) > MAX_COOKIE or any(c < " " or c == "\x7f" for c in text) or not super().set_ok(cookie, request):
            return False
        host = http.cookiejar.request_host(request).lstrip(".")
        names, name = self._names.setdefault(host, set()), (cookie.path, cookie.name)
        if name not in names and len(names) >= MAX_COOKIES:
            return False
        names.add(name)
        if cookie.domain_specified:
            cookie.domain = "." + host
        return True


class PinnedSession(requests.Session):
    """A requests.Session that connects only to public addresses (see PinnedAdapter), and that reads
    a redirect the way a browser does."""

    def __init__(self, allow_loopback: bool = False):
        super().__init__()
        self.allow_loopback = allow_loopback
        self.cookies.set_policy(_OwnCookies())
        pin_session(self, allow_loopback)

    def prepare_request(self, request):
        """requests chooses the cookies by its own policy: those of a host for all the hosts below it too."""
        ready = super().prepare_request(request)
        ready._cookies.set_policy(self.cookies.get_policy())
        if "cookie" not in map(str.lower, [*self.headers, *(request.headers or ())]):
            ready.headers.pop("Cookie", None)
            ready.prepare_cookies(ready._cookies)
        return ready

    def resolve_redirects(self, resp, req, *args, yield_requests=False, **kwargs):
        """requests asks for the next address even when redirects are not followed, and to do so it
        reads the whole answer, however long that is. Nobody here needs it."""
        if yield_requests:
            return iter(())
        return super().resolve_redirects(resp, req, *args, **kwargs)

    def get_redirect_target(self, resp):
        if not resp.is_redirect:
            return None
        url = redirect_target(resp.url, resp.headers["Location"])
        return None if unusable(url) else url


class PoliteSession(PinnedSession):
    """A session that enforces a per-host minimum interval between requests, so
    ww-scraper stays within polite rate limits and never hammers a source. This is how the
    'server stability' compliance rule is enforced in code, not just promised."""

    allow_hosts = None           # a set (host_list): no request goes to another host

    def __init__(self, min_interval: float = 1.0, allow_loopback: bool = False):
        self._limiter = RateLimiter(min_interval)
        super().__init__(allow_loopback)
        self.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json, */*;q=0.5"})
        self.offline = ""        # a reason: every request is refused with it (a replay)

    @property
    def limiter(self) -> RateLimiter:
        return self._limiter

    def send(self, request, **kwargs):
        """Every request goes through here, also those that follow a redirect."""
        if self.offline:
            raise requests.ConnectionError(self.offline)
        host = split(request.url).hostname or ""
        if self.allow_hosts is not None and not host_allowed(host, self.allow_hosts):
            raise HostRefused(f"host not allowed: {host or '?'}")
        self._limiter.wait(host)
        resp = super().send(request, **kwargs)
        if resp.history:                            # each of them came through here by itself, this last one too
            return resp
        if not kwargs.get("stream"):                # requests has read it already
            resp.answer.content = len(resp.content)
            resp.answer.settle()
        self._limiter.heed(host, resp.status_code, resp.headers.get("Retry-After"))
        return resp
