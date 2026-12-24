"""What pages say in schema.org data about things: products, articles, events, job offers.

They say it in many shapes: as one object or a list of them, in an @graph, as the main entity of a page, in an
ItemList, a blog or a calendar, with types written as addresses and dates written as people write them. things() finds
them in all of these. A page that lists things says less about each of them than the thing's own page; Once stores every
thing of a crawl once, as its own page describes it whenever that page was read.
"""
from __future__ import annotations

import collections
import datetime
import hashlib
import re
from typing import NamedTuple

from .. import jsontext
from ..address import split
from ..pii import redact_obj
from ..schema_types import type_names
from ..storage import normalize_url
from ._api import plain

MAX_OBJECTS_PER_PAGE = 2000             # that many are taken out of one page; how many more there are is said
MOST_WAITING = 20_000                   # things known from lists, held in memory until the end of a crawl
# Properties that lead from a page, a blog, a list or a calendar to what is in it. What is only related to a thing, or
# reviewed on the page, is not among them.
_ITS_OWN = ("@included", "mainEntity", "subEvent", "subEvents")
_IN_A_LIST = ("itemListElement", "item", "blogPost", "blogPosts", "dataFeedElement", "event", "events", "hasPart")
_OF_THE_WHOLE = ("name", "location", "organizer", "image", "url", "eventStatus", "eventAttendanceMode")


class Things(NamedTuple):
    own: list                           # what the page is about, and what has no other page
    listed: list                        # what it says about things that have a page of their own
    left: int = 0                       # how many more there were


def top_level(blocks) -> list:
    """The objects of every block; those in an @graph in place of the block itself."""
    out, stack = [], [blocks]
    while stack:
        obj = stack.pop()
        if isinstance(obj, list):
            stack.extend(reversed(obj))
        elif isinstance(obj, dict):
            rest = {k: v for k, v in obj.items() if k not in ("@graph", "@context")}
            if not isinstance(obj.get("@graph"), (list, dict)):
                out.append(rest)
                continue
            if rest.get("@type"):
                stack.append(rest)
            stack.append(obj["@graph"])
    return out


def flatten_jsonld(blocks) -> list:
    """Top-level objects of every block, with @graph members lifted out."""
    return top_level(blocks)[:MAX_OBJECTS_PER_PAGE]


def things(blocks, wanted) -> Things:
    """The objects whose types wanted(names) accepts, wherever a page can put them. A part of an event gets the name,
    the place, ... of the whole when it has none of its own."""
    own, listed, left = [], [], 0
    stack = [(obj, False) for obj in reversed(top_level(blocks))]
    while stack:
        obj, in_a_list = stack.pop()
        if isinstance(obj, list):
            stack.extend((o, in_a_list) for o in reversed(obj))
            continue
        if not isinstance(obj, dict):
            continue
        if wanted(type_names(obj)):
            if len(own) + len(listed) < MAX_OBJECTS_PER_PAGE:
                (listed if in_a_list else own).append(obj)
            else:
                left += 1
        inner = []
        for key in _ITS_OWN:
            parts = obj.get(key)
            if parts and key.startswith("subEvent"):
                whole = {k: obj[k] for k in _OF_THE_WHOLE if k in obj}
                parts = [{**whole, **p} for p in (parts if isinstance(parts, list) else [parts]) if isinstance(p, dict)]
            inner.append((parts, in_a_list))
        for key in _IN_A_LIST:
            thing = obj.get(key)
            if key == "item" and isinstance(thing, dict) and isinstance(obj.get("url"), str):
                thing = {"url": obj["url"], **thing}        # some lists write the address beside the thing
            inner.append((thing, True))
        stack.extend(row for row in reversed(inner) if row[0])
    return Things(own, listed, left)


def site(url: str) -> str:
    return split(normalize_url(url)).netloc.removeprefix("www.")


def place(url: str) -> str:
    """The page an address leads to, without what two links to one page may differ in: www., a slash at the end, the
    parameters that say where a click came from."""
    parts = split(normalize_url(url))
    return f"{parts.netloc.removeprefix('www.')}{parts.path.rstrip('/')}{'?' + parts.query if parts.query else ''}"


def is_here(url: str, page_url: str) -> bool:
    """Is it the address of this page, or of a variant on it?"""
    (there, _, one), (here, _, other) = place(url).partition("?"), place(page_url).partition("?")
    return there == here and (one == other or not one or not other)


def by_page(found: Things, rows, page_url: str) -> Things:
    """The records of things(). rows(obj) gives those of one object, each as (keys for ctx.first_time(), record with
    its "url"). Alone on top of a page a thing is what the page is about, whatever address it gives itself."""
    own, listed = [], []
    for objects, alone in ((found.own, len(found.own) == 1), (found.listed, False)):
        for obj in objects:
            group = rows(obj)
            here = alone or any(is_here(rec["url"], page_url) for _, rec in group)
            (own if here else listed).extend(group)
    return Things(own, listed, found.left)


def _mark(key) -> str:
    """What is written down in place of a key, which may hold a name or an address."""
    return hashlib.blake2b(jsontext.encode(key), digest_size=10).hexdigest()


class Once:
    """Stores every thing of a crawl once, and writes the counts to OUTPUT when the crawl is over.

        count = ctx.counts(pages=0, ..., duplicates=0, onlyInLists=0, leftOut=0)
        with Once(ctx, count, store) as once:
            ctx.crawler().crawl(urls, on_page)              # which calls once.page(found, addresses)

    What a page lists waits until the end, for the thing's own page says more; it is stored then if that page was not
    read, and for now only if the crawl was stopped before its end. store(records, ...) gets records that are new and
    returns how many of them it stored."""

    def __init__(self, ctx, count, store):
        self.ctx, self.count, self.store = ctx, count, store
        self.waiting = sum(len(note["waiting"]) for note in ctx.notes())

    def __enter__(self):
        return self

    def __exit__(self, stopped, *_):
        try:
            if stopped is not None:
                self.ctx.for_now()
            self._store_the_rest()
        finally:
            self.ctx.set_value("OUTPUT", self.count)

    def page(self, found: Things, addresses, *more) -> None:
        """found: what by_page() gives; addresses: those under which the page was asked for and found; more: for store()."""
        if found.left:
            self.ctx.log.warning(f"{addresses[0]}: {found.left} more things on this page are left out")
            self.count.add(leftOut=found.left)
        own, listed = ([([_mark(key) for key in keys], rec) for keys, rec in rows] for rows in found[:2])
        most = self.ctx.budgets.get("maxItems")
        self._store(own, *more)
        if self.waiting + len(listed) > MOST_WAITING or (
                most is not None and self.ctx.stored + self.waiting + len(listed) >= most):
            self.count.add(onlyInLists=self._store(listed))         # enough of them: no use to wait for more
            listed = []
        waiting = []
        for marks, rec in listed:
            if self.ctx.first_time(*(["listed", mark] for mark in marks)):
                there = place(rec["url"])
                rec = redact_obj(rec) if self.ctx.redact else rec   # it is written down with the page
                waiting.append([marks[0], there, jsontext.dumps([marks, rec])])
        self.waiting += len(waiting)
        read = {place(url) for url in (*addresses, *(rec["url"] for _, rec in own))} if own else ()
        if read or waiting:
            self.ctx.note({"read": sorted(read), "waiting": waiting})

    def _store(self, rows, *more) -> int:
        new = [rec for marks, rec in rows if self.ctx.first_time(*marks)]
        self.count.add(duplicates=len(rows) - len(new))
        return self.store(new, *more)

    def _store_the_rest(self) -> None:
        notes = self.ctx.notes()
        read = {there for note in notes for there in note["read"]}
        waiting = {f"listed {mark}": (there, text) for note in notes for mark, there, text in note["waiting"]}
        leading = collections.Counter(there for there, _ in waiting.values())
        for name in self.ctx.pending(waiting, stop=False):
            there, text = waiting[name]
            # two different things with one address: at most one of them is what that page is about
            if there in read and leading[there] == 1:
                self.count.add(duplicates=1)
            else:
                self.count.add(onlyInLists=self._store([jsontext.loads(text)]))


# --- dates ---------------------------------------------------------------------------------

_YEAR_FIRST = re.compile(r"(\d{4})(?:([-/.])(\d\d?)(?:\2(\d\d?))?|(\d\d)(\d\d))?(?!\d|[-/.]?W)")
_YEAR_LAST = re.compile(r"(\d\d?)([-/.])(\d\d?)\2(\d{4})(?!\d)")
_IN_WORDS = re.compile(r"(?:[a-z]+,? +)?(?:(\d\d?)(?:st|nd|rd|th)?[ -]+([a-z]{3,9})\.?,?"
                       r"|([a-z]{3,9})\.? +(\d\d?)(?:st|nd|rd|th)?,?)[ -]+(\d{4})\b", re.I)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_ISO = re.compile(r"\d{4}(-\d\d(-\d\d([T ]\d\d:.*)?)?|\d{4}(T.*)?)?", re.S)


def date(value):
    """The text of a date as the page writes it, or None."""
    value = plain(value)
    return (value.strip() or None) if isinstance(value, str) else None


def _day(year, month, day):
    try:
        return datetime.date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def days(text):
    """(first, last): the days a date can mean, as YYYY-MM-DD, or None when it cannot be read. 2027-01-15T19:00,
    15.01.2027 and January 15, 2027 mean one day, 2027-01 any day of a month, and 04/05/2027 the fifth of April in one
    country and the fourth of May in another."""
    if m := _YEAR_FIRST.match(text or ""):
        year, month, day = m[1], m[3] or m[5], m[4] or m[6]
        if day:
            found = [_day(year, month, day)]
        elif month:
            found = [_day(year, month, 1), *(_day(year, month, d) for d in range(28, 32))]
        else:
            found = [_day(year, 1, 1), _day(year, 12, 31)]
    elif m := _YEAR_LAST.match(text or ""):
        found = [_day(m[4], m[3], m[1]), _day(m[4], m[1], m[3]) if m[2] != "." else None]
    elif (m := _IN_WORDS.match(text or "")) and (m[2] or m[3])[:3].lower() in _MONTHS:
        found = [_day(m[5], _MONTHS.index((m[2] or m[3])[:3].lower()) + 1, m[1] or m[4])]
    else:
        found = []
    found = sorted(filter(None, found))
    return (found[0], found[-1]) if found else None


def odd_dates(rec: dict, *names) -> list:
    """An issue for every one of these dates that is not written as ISO 8601: search engines leave such a date out."""
    return [f"{name} is not an ISO 8601 date: {rec[name][:40]!r}" for name in names
            if rec[name] and not (_ISO.fullmatch(rec[name]) and days(rec[name]))]
