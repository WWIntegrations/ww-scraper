"""sitemap: discover sitemaps (robots.txt Sitemap: lines, then /sitemap.xml), follow
sitemap indexes, and output every listed URL with lastmod/changefreq/priority.
Supports XML, gzip-compressed XML and plain-text sitemaps, in any encoding a page may have
(see ww_scraper/flatxml.py for how they are read)."""
from __future__ import annotations

import collections
import zlib

from ..actor import MIN_INTERVAL, REDACT, START_URLS, Actor
from ..address import absolute
from ..compliance import origin_of
from ..crawler import decode_body
from ..flatxml import FlatXMLError, read_records
from ..schema import STR, STR_OR_NULL, shape

SITEMAP_TYPES = ("application/xml", "text/xml", "application/x-gzip", "application/gzip",
                 "application/octet-stream", "text/plain", "application/rss+xml")
MAX_UNCOMPRESSED = 50 * 1024 * 1024  # sitemap protocol limit
GZIP = b"\x1f\x8b"
_PIECE = 16 * 1024          # of a compressed file: what is lost before a damaged place
_MOST_MEMBERS = 10_000


# limits are per origin; this caps a whole run (100 start URLs x maxUrls could be 100M rows)
RUN_URL_CAP = 2_000_000


class SitemapError(ValueError):
    pass


def _gunzip(data: bytes, notes: list) -> bytes:
    """All members of a gzip file; of a damaged one, what comes before the damage."""
    out, size, at, members = [], 0, 0, 1
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        while at < len(data):
            piece = d.decompress(data[at:at + _PIECE])
            at += _PIECE
            out.append(piece)
            size += len(piece)
            if size > MAX_UNCOMPRESSED:
                raise SitemapError("decompressed sitemap exceeds 50 MB")
            if d.eof:
                at = min(at, len(data)) - len(d.unused_data)
                members += 1
                if data[at:at + 2] != GZIP:         # padding
                    return b"".join(out)
                if members > _MOST_MEMBERS:
                    raise SitemapError("too many parts in the compressed file")
                d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        notes.append("the compressed file breaks off")
    except zlib.error:
        notes.append("the compressed file is damaged")
    return b"".join(out)


def parse_sitemap(data: bytes, content_type: str = "", notes: list = None):
    """Return (kind, entries): kind 'index' -> list of sitemap URLs,
    kind 'urlset' -> list of dicts {url, lastmod, changefreq, priority}.
    content_type: the header it came with, for the encoding. notes: a list that is told what is
    missing, when the file is damaged or breaks off or an entry has no address."""
    notes = [] if notes is None else notes
    if data[:2] == GZIP:
        data = _gunzip(data, notes)
    if len(data) > MAX_UNCOMPRESSED:
        raise SitemapError("sitemap exceeds 50 MB")
    text = decode_body(data, content_type).lstrip("\ufeff \t\r\n")
    if not text.startswith("<"):
        urls = [ln.strip() for ln in text.splitlines()]
        urls = [u for u in urls if u.startswith(("http://", "https://"))]
        if not urls:
            raise SitemapError("not a sitemap (neither XML nor a list of addresses)" if text else "the file is empty")
        return "urlset", [{"url": u} for u in urls]
    try:
        doc = read_records(text, {"urlset": "url", "sitemapindex": "sitemap"}, ("loc", "lastmod", "changefreq", "priority"))
    except FlatXMLError as e:
        raise SitemapError(str(e) if "DOCTYPE" in str(e) else f"not a sitemap ({e})") from None
    if not doc.whole and not notes:
        notes.append("it breaks off before its end")
    entries = [(e.get("loc", "").strip(), e) for e in doc.items]
    nameless = sum(1 for loc, _ in entries if not loc)
    if nameless:
        notes.append(f"{nameless} entries without an address")
    if doc.root == "sitemapindex":
        return "index", [loc for loc, _ in entries if loc]
    return "urlset", [{"url": loc, **{k: e.get(k, "").strip() or None for k in ("lastmod", "changefreq", "priority")}}
                      for loc, e in entries if loc]


class Sitemap(Actor):
    name = "sitemap"
    title = "Sitemap Extractor"
    description = "Find a site's sitemaps (robots.txt, /sitemap.xml, indexes) and list their URLs."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxSitemaps": {"type": "integer", "default": 50, "minimum": 1, "maximum": 1000,
                            "description": "Sitemap files read per origin"},
            "maxUrls": {"type": "integer", "default": 10000, "minimum": 1, "maximum": 1_000_000,
                        "description": "URLs listed per origin"},
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        "url sitemap origin", url=STR, sitemap=STR, origin=STR, lastmod=STR_OR_NULL, changefreq=STR_OR_NULL,
        priority=STR_OR_NULL)}

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler(max_bytes=MAX_UNCOMPRESSED)
        summary = {note.pop("origin"): note for note in ctx.notes()}
        try:
            # both limits apply per origin: one site with 300,000 URLs must not leave the
            # sites after it looking as if they had no sitemap
            for origin in ctx.pending(origin_of(u) for u in inp["startUrls"]):
                self._site(ctx, crawler, origin, RUN_URL_CAP - sum(s["urls"] for s in summary.values()), summary)
                ctx.note(dict(summary[origin], origin=origin))
        finally:
            ctx.set_value("OUTPUT", summary)
        says = []
        for what, sites in (
                ("maxSitemaps or maxUrls reached, the list is incomplete", [o for o, s in summary.items() if s["truncated"]]),
                ("no sitemap", [o for o, s in summary.items() if not s["sitemaps"]])):
            if sites:
                more = f" and {len(sites) - 3} more" if len(sites) > 3 else ""
                says.append(f"{what}: {', '.join(sites[:3])}{more}")
        if says:
            ctx.set_status_message("; ".join(says))

    @staticmethod
    def _site(ctx, crawler, origin, room, summary) -> None:
        inp, total = ctx.input, 0
        fetched = skipped = 0                 # skipped: sitemaps or URLs left out by a limit
        entry = crawler.robots.get(origin + "/")
        named = [u for u in (absolute(origin + "/robots.txt", u) for u in entry.sitemaps) if u]
        todo = collections.deque([*named, origin + "/sitemap.xml"])
        seen, seen_urls = set(), set()
        # until the site is done, the summary says that something is missing
        found = summary[origin] = {"robotsSitemaps": entry.sitemaps, "sitemaps": [], "urls": 0, "truncated": True}
        while todo and fetched < inp["maxSitemaps"] and not skipped:
            ctx.check_abort()
            sm = todo.popleft()
            if sm in seen:
                continue
            seen.add(sm)
            res = crawler.fetch(sm, accept_types=SITEMAP_TYPES)
            fetched += 1
            if not res.ok:
                if res.status != 404 or sm in named:        # /sitemap.xml is a guess, robots.txt gives its word
                    ctx.record_failure(sm, res.failure)
                continue
            notes: list = []
            try:
                kind, entries = parse_sitemap(res.body, res.headers.get("content-type", ""), notes)
            except SitemapError as e:
                ctx.record_failure(sm, str(e))
                continue
            if notes:
                ctx.record_failure(sm, "read in part: " + ", ".join(notes))
            found["sitemaps"].append({"url": sm, "kind": kind, "entries": len(entries)})
            if kind == "index":
                # the queue never grows past what maxSitemaps can still fetch: a hostile
                # index with a million entries must not fill memory
                free = max(0, inp["maxSitemaps"] - fetched - len(todo))
                new = [u for u in (absolute(sm, e) for e in entries) if u and u not in seen]
                skipped += max(0, len(new) - free)
                todo.extend(new[:free])
                continue
            batch = []
            for e in entries:
                url = absolute(sm, e["url"])
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                if total >= min(inp["maxUrls"], room):
                    skipped += 1
                    break
                batch.append(dict(e, url=url, sitemap=sm, origin=origin))
                total += 1
            ctx.push_data(batch)
            found["urls"] = total
        skipped += len(set(todo) - seen)      # queued sitemaps never fetched
        found["truncated"] = skipped > 0
        if skipped:
            ctx.log.warning(f"{origin}: stopped at maxSitemaps={inp['maxSitemaps']} / "
                            f"maxUrls={inp['maxUrls']}; the sitemap list is incomplete")
