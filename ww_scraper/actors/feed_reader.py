"""feed-reader: find the RSS / Atom feeds a page advertises (<link rel="alternate">) or
read feed URLs given directly, and output their entries (see ww_scraper/flatxml.py for how
they are read: no XML parser, DOCTYPE/ENTITY declarations refused)."""
from __future__ import annotations

from ..actor import MIN_INTERVAL, REDACT, START_URLS, Actor
from ..address import absolute
from ..crawler import decode_body
from ..flatxml import LINKS, FlatXMLError, attribute, read_records
from ..schema import STR, one_of, shape

FEED_CONTENT_TYPES = ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml",
                      "text/html", "application/xhtml+xml")
MAX_FEED_BYTES = 10 * 1024 * 1024
# element of an entry -> field of an item; of several for one field, the first here wins
_FIELDS = {"title": "title", "link": "link", "guid": "id", "id": "id", "pubdate": "published", "published": "published",
           "dc:date": "published", "updated": "updated", "description": "summary", "summary": "summary",
           "itunes:summary": "summary"}


class FeedError(ValueError):
    pass


def _one_line(text: str, most: int) -> str:
    return " ".join(text.split())[:most]


def parse_feed(data: bytes, content_type: str = "", notes: list = None):
    """Return (kind, title, entries); kind is 'rss' or 'atom'. Each entry is a dict with
    title, link, id, published, updated, summary (those that are present).
    content_type: the header it came with, for the encoding. notes: a list that is told when the
    feed breaks off."""
    if len(data) > MAX_FEED_BYTES:
        raise FeedError("feed exceeds 10 MB")
    try:
        doc = read_records(decode_body(data, content_type), {"rss": "item", "rdf": "item", "feed": "entry"}, _FIELDS,
                           inside=("channel",))
    except FlatXMLError as e:
        raise FeedError(str(e) if "DOCTYPE" in str(e) else f"not a feed ({e})") from None
    if not doc.whole and notes is not None:
        notes.append("it breaks off before its end")
    entries = []
    for item in doc.items:
        entry = {}
        for attrs in item.get(LINKS, ()):
            if attribute(attrs, "rel") in ("", "alternate") and (href := attribute(attrs, "href").strip()):
                entry.setdefault("link", href)
        for name, key in _FIELDS.items():
            if text := _one_line(item.get(name, ""), 2000):
                entry.setdefault(key, text)
        if entry:
            entries.append(entry)
    return "atom" if doc.root == "feed" else "rss", _one_line(doc.head.get("title", ""), 300), entries


class FeedReader(Actor):
    name = "feed-reader"
    title = "Feed Reader"
    description = "Discover RSS / Atom feeds and output their entries."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxFeeds": {"type": "integer", "default": 10, "minimum": 1, "maximum": 200},
            "maxEntriesPerFeed": {"type": "integer", "default": 100, "minimum": 1, "maximum": 5000},
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        "feedUrl feedTitle feedType", feedUrl=STR, feedTitle=STR, feedType=one_of("rss", "atom"), title=STR, link=STR,
        id=STR, published=STR, updated=STR, summary=STR)}

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler()

        def of(key) -> list:
            """What was noted under this key, about every address so far."""
            return [value for note in ctx.notes() for value in note.get(key, ())]

        def named() -> list:
            return list(dict.fromkeys(of("feeds")))

        try:
            for start in ctx.pending(inp["startUrls"]):
                res = crawler.fetch(start, accept_types=FEED_CONTENT_TYPES, max_bytes=MAX_FEED_BYTES)
                if not res.ok:
                    ctx.record_failure(start, res.failure)
                elif res.is_html:
                    feeds = [f["url"] for f in res.page().feeds]
                    if not feeds:
                        ctx.record_failure(start, "no feed: the page names none")
                    ctx.note({"feeds": feeds})
                else:
                    self._read(ctx, start, res, of("read"))
            for url in ctx.pending(named()[:inp["maxFeeds"]]):
                read = of("read")
                if url in read:
                    continue
                res = crawler.fetch(url, accept_types=FEED_CONTENT_TYPES, max_bytes=MAX_FEED_BYTES)
                if not res.ok or res.is_html:
                    ctx.record_failure(url, res.error or f"HTTP {res.status} ({res.content_type})")
                else:
                    self._read(ctx, url, res, read)
        finally:
            notes = ctx.notes()
            out = {"feeds": sum("read" in note for note in notes), "entries": ctx.dataset.count(),
                   "invalid": sum(note.get("invalid", False) for note in notes)}
            left = {"feedsLeftOut": len(named()[inp["maxFeeds"]:]), "entriesLeftOut": sum(note.get("left", 0) for note in notes)}
            ctx.set_value("OUTPUT", {**out, **{key: n for key, n in left.items() if n}})
            cut = [f"{left[key]} {what}" for key, what in (("feedsLeftOut", "feed(s) by maxFeeds"),
                                                          ("entriesLeftOut", "entries by maxEntriesPerFeed")) if left[key]]
            if cut:
                ctx.set_status_message("left out: " + ", ".join(cut))

    @staticmethod
    def _read(ctx, url, res, read) -> None:
        final = res.final_url or url
        if final in read:                           # given as an address and named by a page as well
            return
        notes: list = []
        try:
            kind, title, entries = parse_feed(res.body, res.headers.get("content-type", ""), notes)
        except FeedError as e:
            ctx.note({"invalid": True})
            ctx.record_failure(final, f"feed: {e}")
            return
        if notes:
            ctx.record_failure(final, "read in part: " + ", ".join(notes))
        for e in entries:
            if e.get("link"):
                e["link"] = absolute(final, e["link"])
        most = ctx.input["maxEntriesPerFeed"]
        ctx.push_data([dict(e, feedUrl=final, feedTitle=title, feedType=kind) for e in entries[:most]])
        ctx.note({"read": [url, final], "left": len(entries[most:])})
