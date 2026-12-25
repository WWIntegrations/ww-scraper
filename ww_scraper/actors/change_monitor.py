"""change-monitor: crawl a site, hash the main content of each page and compare with the
snapshot kept from the previous run under the same monitorName. Reports pages that are
new, changed or removed (404/410). The snapshot lives in the key-value store
`monitor-<monitorName>`; only hashes, titles, word counts, HTTP validators (ETag,
Last-Modified) and the URLs a page links to are kept, never page text.

With conditionalRequests (the default) a page seen before is asked for with
If-None-Match / If-Modified-Since. A server that answers 304 sends no body, so the page
counts as unchanged without being downloaded again, and its links from the last run are
still followed, so pages reachable only through it are not missed.

What is found is stored page by page, and the snapshot takes over only what was stored: a change that a
stopped run did not get to is reported by the next one."""
from __future__ import annotations

import collections
import hashlib

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor, _now)
from ..crawler import validator_of
from ..schema import INT, STR, one_of, shape

SNAPSHOT_KEY = "SNAPSHOT"
MAX_LINKS = 500


def content_hash(markdown: str) -> str:
    return hashlib.sha256(" ".join(markdown.split()).encode("utf-8")).hexdigest()


def _snapshot(kept) -> dict:
    """What a store holds, as this version reads it."""
    kept = kept if isinstance(kept, dict) else {}
    pages = kept.get("pages") if isinstance(kept.get("pages"), dict) else {}
    return dict(kept, pages={u: p for u, p in pages.items() if isinstance(p, dict) and isinstance(p.get("hash"), str)})


def _taken_over(kept, notes: dict, run_id: str) -> dict:
    """The snapshot with what a run found. Pages it could not check stay as they are, so one failed fetch does
    not read as "new" later."""
    pages = _snapshot(kept)["pages"]
    for url, note in notes.items():
        if note["page"]:
            pages[url] = note["page"]
        elif note["change"]:
            pages.pop(url, None)
    return {"savedAt": _now(), "runId": run_id, "pages": pages}


class ChangeMonitor(Actor):
    name = "change-monitor"
    title = "Change Monitor"
    description = "Report pages that are new, changed or removed since the previous run."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "monitorName": {"type": "string", "default": "default", "minLength": 1, "maxLength": 40,
                            "description": "Name of the snapshot to compare with (letters, digits, - and _)"},
            "maxPages": {"type": "integer", "default": 50, "minimum": 1, "maximum": 10000},
            "maxDepth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 20},
            "includeUnchanged": {"type": "boolean", "default": False},
            "conditionalRequests": {"type": "boolean", "default": True,
                                    "description": "Ask with ETag / Last-Modified; a 304 means unchanged, no download"},
            "everyAddress": EVERY_ADDRESS,
            "minIntervalSecs": MIN_INTERVAL,
            "maxConcurrency": CONCURRENCY,
            "autoscaleConcurrency": AUTOSCALE,
            "render": RENDER,
            "waitForSelector": WAIT_FOR,
            "browserActions": BROWSER_ACTIONS,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        "url change title wordCount", url=STR, change=one_of("new", "changed", "removed", "unchanged"), title=STR,
        wordCount=INT, previousTitle=STR, wordCountDelta=INT)}

    @staticmethod
    def _store(data) -> str:
        name = data["monitorName"]
        if not all(c.isalnum() and c.isascii() or c in "-_" for c in name):
            raise ValueError("monitorName: use letters, digits, - and _ only")
        return f"monitor-{name}"

    def memory(self, data):
        return [(self._store(data), SNAPSHOT_KEY)]

    def run(self, ctx):
        inp = ctx.input
        store = ctx.storage.kv(self._store(inp))
        previous = _snapshot(store.get(SNAPSHOT_KEY))
        pages = previous["pages"]
        crawler = ctx.crawler()
        # the snapshot is another one when this run was stopped and goes on
        state = ctx.use_state({"firstRun": not previous.get("savedAt"), "previousRunAt": previous.get("savedAt")})
        ctx.persist_state()
        if inp["conditionalRequests"]:
            for url, page in pages.items():
                if page.get("etag") or page.get("lastModified"):
                    crawler.validators[url] = {"etag": page.get("etag"), "lastModified": page.get("lastModified")}
                if isinstance(page.get("links"), list):
                    crawler.known_links[url] = [u for u in page["links"] if isinstance(u, str)][:MAX_LINKS]

        def look(url, res, doc):
            """(what became of the page, its entry in the new snapshot)"""
            before = pages.get(url)
            if res.not_modified and before:
                return "notModified", before
            if res.excluded:
                return "excluded", None         # its signals now rule the run's purpose out, or it says noindex
            if doc is not None:
                entry = {"hash": content_hash(doc.markdown), "title": doc.title[:300],
                         "wordCount": doc.word_count, **validator_of(res.headers)}
                if not doc.nofollow and not res.nofollow:
                    links = sorted({link["url"].partition("#")[0] for link in doc.links
                                    if link["url"].startswith(("http://", "https://"))})[:MAX_LINKS]
                    if links:
                        entry["links"] = links
                return "new" if before is None else "changed" if before["hash"] != entry["hash"] else "unchanged", entry
            if res.status in (404, 410) and before:
                return "removed", None
            return "", None

        def record(url, res, doc):
            change, entry = look(url, res, doc)
            if not change and res.failure and res.status not in (404, 410):
                ctx.record_failure(url, res.failure)
            if change in ("new", "changed", "removed") or change in ("unchanged", "notModified") and inp["includeUnchanged"]:
                now, before = entry or {}, pages.get(url) or {}
                item = {"url": url, "change": "unchanged" if change == "notModified" else change,
                        "title": now.get("title", before.get("title", "")), "wordCount": now.get("wordCount", 0)}
                if change == "changed":
                    item["previousTitle"] = before.get("title", "")
                    item["wordCountDelta"] = now["wordCount"] - before.get("wordCount", 0)
                ctx.push_data(item)
            ctx.note({"url": url, "change": change, "page": entry})

        def on_page(res, req, doc):
            record((res.final_url or req["url"]).partition("#")[0], res, doc)

        def shown(res):
            return res.page(hidden=True)        # a change in what nobody sees is not a change of the page

        try:
            crawler.crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"],
                          max_depth=inp["maxDepth"], parse=shown)
            if "unreached" not in state:        # pages known from the last run: ask for them directly
                state["unreached"] = sorted(set(pages) - {note["url"] for note in ctx.notes()})[:inp["maxPages"]]
            for url in ctx.pending(state["unreached"]):
                res = crawler.fetch(url)
                record(url, res, crawler.admit(res, shown(res) if res.ok and res.is_html else None))
        finally:
            notes = {note["url"]: note for note in ctx.notes()}
            of = collections.Counter(note["change"] for note in notes.values())
            ctx.set_value("OUTPUT", {
                "monitorName": inp["monitorName"], "firstRun": state["firstRun"], "new": of["new"], "changed": of["changed"],
                "removed": of["removed"], "unchanged": of["unchanged"] + of["notModified"],
                "notModified": of["notModified"], "previousRunAt": state["previousRunAt"]})
            if any(of[change] for change in of if change):
                store.update(SNAPSHOT_KEY, lambda kept: _taken_over(kept, notes, ctx.run_id))
