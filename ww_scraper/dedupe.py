"""Duplicate pages: skip URLs that lead to a page the crawl already has.

Sites reach one page through many URLs: a print view (?view=print), the same parameters in
another order, a trailing slash, an old path that redirects. The request queue already
drops fragments and tracking parameters (storage.normalize_url). This guard goes further,
and only on evidence the site itself gives:

- Every fetched page registers its request URL and its final URL after redirects. A later URL
  whose key is already registered is skipped before it is fetched, and a redirect to a
  registered page stops before the second hop.
- rel=canonical is heard only when it keeps the page's host and path. A site that points every page
  at its home page (a common mistake) therefore never makes pages look like duplicates of each other.
- Where the canonical leaves out a parameter, the site says that the parameter does not change the
  page. It is believed when the two pages have the same title, first heading and words. Templates that
  call every page of a list (?page=2), or every product (?id=7), by the one address without
  the parameter are as common, and those pages differ.
- From pages compared like that the guard learns, per host, which parameters change nothing: a
  value after LEARN_AFTER pages that agreed (?view=print), any value after LEARN_AFTER values that did
  (?variant=...). One page that disagrees ends that: page=1 may be the list itself, page=2 is not.
- How an address ends counts as one of its parameters: /a/ and /a can be one page or two, and that is
  learned, and taken back, in the same way.
- Until that is known every such address is fetched. So the original of the first ones, if it waits in the
  queue as well, is read next (asks()) and not when its turn comes: that spares the site the other copies.
- What is known changes while a site is crawled, and then the keys of all pages read before are made anew. So a page
  that was read as a copy need not be read as the original, once the copies are known to be copies, and a page that was
  taken for a copy does not stand for the original any longer, once its parameter turns out to matter. Two pages that were
  read and differ, but would have one key now, show that it does. A host teaches _MOST_LEARNED things at most: otherwise
  one that goes on teaching and taking back would cost more with every page.
- A page that asks not to be indexed, or that its links are not followed, stands for no other address: print views often
  say so, and the page itself does not. It is compared like any other.
- What cannot be known: a value that does change the page is skipped when three others, or three pages, had shown that the
  parameter changes nothing. So the crawl says in its log what it learned, and with dedupe=False reads every address.
"""
from __future__ import annotations

import base64
import collections
import functools
import re
import threading
import zlib
from array import array
from typing import NamedTuple
from urllib.parse import urlunsplit

from .address import split
from .storage import _param_name, normalize_url

LEARN_AFTER = 3
SAME = 0.9                  # share of the shorter page's words that the other one has too
_SKETCH = 64                # words of a page that are kept for comparing it: those with the smallest checksums
_MOST_CLAIMS = 20
_MOST_ASKED = 20            # originals of a host that are read before their turn
_MOST_VALUES = 100
_MOST_LEARNED = 100         # parameters, or values of them, that a host may teach to mean nothing
_WORD = re.compile(r"\w+")
_ENDS = SLASH, NO_SLASH = "a slash at the end", "a missing slash at the end"      # with spaces, as no parameter of an address


@functools.lru_cache(maxsize=256)          # one page asks about the same few addresses again and again
def _split(url: str):
    """An address in its one spelling, and its parameters. The home page and a file can end in one way only."""
    p = split(normalize_url(url))
    params = tuple(part for part in p.query.split("&") if part)
    name = p.path.rpartition("/")[2]
    if p.path != "/" and "." not in name:
        params += (NO_SLASH if name else SLASH,)
    return p, params


def _strip_slash(path: str) -> str:
    return path[:-1] if len(path) > 1 and path.endswith("/") else path


# --- what a page holds, in a line ------------------------------------------------------
def fingerprint(title: str, heading: str, text: str) -> str:
    """The title and first heading of a page, and enough of its words to compare it with another page.
    About 350 characters, the same in every process: it is kept with the request queue."""
    head = f"{zlib.crc32(' '.join(f'{title} {heading}'.lower().split()).encode('utf-8', 'replace')):08x}"
    words = {zlib.crc32(w.encode("utf-8", "replace")) for w in set(_WORD.findall(text.lower()))}
    few = array("I", sorted(words)[:_SKETCH])
    return f"{head}:{len(words)}:{base64.b64encode(few.tobytes()).decode('ascii')}"


@functools.lru_cache(maxsize=256)
def _read(mark: str):
    head, _, rest = mark.partition(":")
    count, _, few = rest.partition(":")
    words = array("I")
    try:
        words.frombytes(base64.b64decode(few, validate=True))
        return head, int(count or -1), frozenset(words)
    except ValueError:                      # not written by this function
        return head, -1, frozenset()


def same_page(a: str, b: str) -> bool:
    """Two fingerprints of pages that show the same: the same title and heading, and SAME of the words of one are
    in the other. Where there is none, nothing speaks against the canonical address."""
    if not a or not b:
        return True
    (head_a, n_a, few_a), (head_b, n_b, few_b) = _read(a), _read(b)
    if head_a != head_b:
        return False
    if n_a < 0 or n_b < 0:                  # what one of them said is not known
        return False
    if not n_a or not n_b:
        return n_a == n_b
    sample = sorted(few_a | few_b)[:_SKETCH]
    share = sum(1 for w in sample if w in few_a and w in few_b) / len(sample)      # of all words of the two
    return share * (n_a + n_b) / (1 + share) >= SAME * min(n_a, n_b)


def _shows(page, other) -> bool:
    """Whether two pages that have one key are one page: at one address they are, whatever changed there meanwhile."""
    return page.mark == other.mark or _split(page.url) == _split(other.url) or same_page(page.mark, other.mark)


# --- the guard -------------------------------------------------------------------------
class _Evidence:
    """What the pages of one host say about one parameter."""

    __slots__ = ("agreed", "against")

    def __init__(self):
        self.agreed: dict = {}              # value -> pages that were the same without it
        self.against: set = set()           # values that made a difference

    def add(self, value: str, agrees: bool) -> None:
        if not agrees:
            self.agreed.pop(value, None)
            if len(self.against) < _MOST_VALUES:
                self.against.add(value)
        elif value in self.agreed or len(self.agreed) < _MOST_VALUES:
            self.agreed[value] = self.agreed.get(value, 0) + 1

    def learned(self, value, after: int) -> bool:
        if value in self.against:
            return False
        return self.agreed.get(value, 0) >= after or not self.against and len(self.agreed) >= after


class _Page(NamedTuple):
    """A page the crawl has read."""
    url: str
    mark: str                               # its fingerprint
    original: str                           # the address it calls its original
    left: str                               # what the crawl left of it: "noindex" its text, "nofollow" the way on, or both

    @property
    def stored(self) -> bool:
        return "noindex" not in self.left


class _Host:
    """The pages read from one host, and what is known from them about its addresses."""

    def __init__(self):
        self.evidence: dict = {}            # parameter -> _Evidence
        self.pages: list = []               # in the order they were read
        self.seen: dict = {}                # key -> the page that has it
        self.alone: set = set()             # addresses of pages of which something was left: they stand for no other one
        self.claims: dict = {}              # key of an original that is not stored -> the pages that name it
        self.outdated = False               # these keys were made before something became known
        self.learned = 0                    # how often something was found to mean nothing
        self.asked = 0                      # originals that were read before their turn


class DuplicateGuard:
    def __init__(self, learn_after: int = LEARN_AFTER):
        self.learn_after = learn_after
        self.log = None                     # told what is learned: a page that somebody misses may have been taken for a copy
        self._hosts: dict = collections.defaultdict(_Host)
        self._lock = threading.RLock()

    # -- keys -------------------------------------------------------------------------
    def _learned(self, host: _Host, param: str) -> bool:
        evidence = host.evidence.get(_param_name(param))
        return evidence is not None and evidence.learned(param.partition("=")[2], self.learn_after)

    def key(self, url: str) -> str:
        p, params = _split(url)
        with self._lock:
            host = self._hosts[p.netloc]
            kept = [x for x in params if x not in _ENDS and not self._learned(host, x)]
            path = _strip_slash(p.path) if any(self._learned(host, x) for x in _ENDS) else p.path
        return urlunsplit((p.scheme, p.netloc, path, "&".join(kept), ""))

    def _host(self, url: str) -> _Host:
        """The host of a URL, with the keys its pages have by what is known now."""
        host = self._hosts[_split(url)[0].netloc]
        while host.outdated:                # again when that shows that something was learned wrongly
            pages, host.pages, host.seen, host.claims, host.outdated = host.pages, [], {}, {}, False
            for page in pages:
                self._note(host, page)
        return host

    def _note(self, host: _Host, page: _Page) -> None:
        """The crawl has read this page."""
        host.pages.append(page)
        if page.left:
            host.alone.add(_split(page.url)[0])
        k = self.key(page.url)
        other = host.seen.get(k)
        if other is None:
            host.seen[k] = page
        else:
            if not _shows(page, other):
                self._compared(page.url, other.url, False)
                self._compared(other.url, page.url, False)
            if (page.stored, not page.left) > (other.stored, not other.left):
                host.seen[k] = page
        if page.stored:
            host.claims.pop(k, None)
        if page.original:
            k = self.key(page.original)
            if k not in host.seen or not host.seen[k].stored:
                claims = host.claims.setdefault(k, [])
                if len(claims) < _MOST_CLAIMS:
                    claims.append(page)

    def seen(self, url: str) -> bool:
        """Whether nobody need read this address: the crawl has the page it leads to."""
        with self._lock:
            host = self._host(url)
            page = host.seen.get(self.key(url))
            return page is not None and not page.left or _split(url)[0] in host.alone

    # -- after a fetch ----------------------------------------------------------------
    def register(self, request_url: str, final_url: str = "", canonical: str = "", mark: str = "", left: str = "") -> bool:
        """Record a fetched page. Returns True when it is a duplicate of a page registered earlier: the same
        final URL, or a trusted canonical of a page that shows the same (mark: its fingerprint).
        left: what the crawl leaves of it (see _Page)."""
        final_url = final_url or request_url
        with self._lock:
            named = canonical if canonical and self._trust(final_url, canonical) else ""
            if named:
                kept = _split(named)[1]
                self._learn(final_url, [x for x in _split(final_url)[1] if x in kept], False)     # what the site keeps matters
            host, page = self._host(final_url), _Page(final_url, mark, named, left)
            k = self.key(final_url)
            known, again = host.seen.get(k), _split(final_url)[0] in host.alone
            duplicate = known is not None and known.stored and _shows(page, known)
            if not duplicate and named and self.key(named) != k:
                duplicate = self._variant(host, page)
            if not duplicate:
                for other in host.claims.get(k, ()):            # pages read before may have called it their original
                    same = same_page(mark, other.mark)
                    self._compared(other.url, final_url, same)
                    duplicate = duplicate or same and other.stored
            self._note(self._host(final_url), page._replace(original="") if duplicate else page)
            if request_url != final_url:
                self._note(self._host(request_url), page._replace(url=request_url, original=""))
        return duplicate or again

    def asks(self, url: str, canonical: str) -> bool:
        """Whether the page at url, just registered, should be compared with its original at once: nobody has read that
        one, and what the parameters mean that it leaves out is still open."""
        with self._lock:
            host = self._host(url)
            if not canonical or not self._trust(url, canonical) or self.key(canonical) not in host.claims:
                return False
            left_out = [x for x in _split(url)[1] if x not in _split(canonical)[1]]
            known = [host.evidence[name] for name in map(_param_name, left_out) if name in host.evidence]
            if all(self._learned(host, x) for x in left_out) or any(evidence.against for evidence in known):
                return False
            host.asked += 1
            return host.asked <= _MOST_ASKED

    def _variant(self, host: _Host, page: _Page) -> bool:
        """Whether a page shows what the page shows that it calls its original, or another one that does so."""
        k = self.key(page.original)
        if k in host.seen:
            same = same_page(page.mark, host.seen[k].mark)
            self._compared(page.url, page.original, same)
            if host.seen[k].stored:
                return same
        for other in host.claims.get(k, ()):
            same = same_page(page.mark, other.mark)
            self._compared(page.url, other.url, same)
            self._compared(other.url, page.url, same)
            if same and other.stored:
                return True
        return False

    @staticmethod
    def _trust(url: str, canonical: str) -> bool:
        u, c = _split(url)[0], _split(canonical)[0]
        return (u.scheme, u.netloc) == (c.scheme, c.netloc) and _strip_slash(u.path) == _strip_slash(c.path)

    def _compared(self, url: str, other: str, agrees: bool) -> None:
        """The two pages show the same, or do not: what that says about the parameters only the first one has."""
        others = _split(other)[1]
        self._learn(url, [x for x in _split(url)[1] if x not in others], agrees)

    def _learn(self, url: str, params: list, agrees: bool) -> None:
        """One more page of this host says that these parameters change nothing (agrees), or something."""
        netloc = _split(url)[0].netloc
        host = self._hosts[netloc]
        for x in params:
            if agrees and host.learned >= _MOST_LEARNED:
                break
            value, evidence = x.partition("=")[2], host.evidence.setdefault(_param_name(x), _Evidence())
            before, any_before = evidence.learned(value, self.learn_after), evidence.learned(None, self.learn_after)
            evidence.add(value, agrees)
            if before != evidence.learned(value, self.learn_after):     # also when it holds for any value now, or for none
                host.outdated = True
                host.learned += agrees
                any_value = any_before or evidence.learned(None, self.learn_after)
                self._say(netloc, x if x in _ENDS else f"?{x.partition('=')[0]}=..." if any_value else f"?{x}", agrees)

    def _say(self, netloc: str, part: str, agrees: bool) -> None:
        if self.log:
            self.log.info(f"{netloc}: {part[:100]} " + (
                "changes nothing in a page: addresses that differ in nothing else are read once (everyAddress reads them all)"
                if agrees else "changes the page after all"))

    def stats(self) -> dict:
        """host -> parameters whose value no longer matters."""
        with self._lock:
            out = {name: sorted(p for p, evidence in host.evidence.items()
                                if any(evidence.learned(v, self.learn_after) for v in (*evidence.agreed, None)))
                   for name, host in self._hosts.items()}
        return {name: params for name, params in out.items() if params}
