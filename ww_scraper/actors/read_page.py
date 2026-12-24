"""read-page: the text of the given pages, one item per address, to be read in parts and quoted
(ww_scraper/reading.py, the MCP tools read_page and check_quotes, `ww-scraper read`).

Only the addresses given are read; no link is followed. The text is stored as it is read and
quoted later: one kind of line end, composed accents, personal data masked, and without the
characters no reader sees. Text the page hides from its visitors is kept apart from the text it
shows, in `hiddenText`, because an instruction hidden there is not a statement of the page. What a
visitor can open, such as the answers of a list of questions, is part of the text (`foldedChars`).

A page marked noindex is read, and says so in the item: reading one page for a user is not an
index. With the purpose "search" it is left out."""
from __future__ import annotations

import datetime
import hashlib
import posixpath
from urllib.parse import unquote, urlsplit

from ..actor import (ACCEPT_LANGUAGE, CONCURRENCY, MIN_INTERVAL, REDACT, RENDER, START_URLS, WAIT_FOR, Actor)
from ..crawler import HTML_TYPES
from ..extract import heading
from ..reading import clean, is_markdown, one_line
from ..schema import BOOL, INT, STR, STR_OR_NULL, STRS, shape
from ..usage import USAGE
from .website_content_crawler import WHOLE_PAGE

_TEXT_KINDS = frozenset(("json", "xml", "yaml", "x-yaml", "toml", "x-ndjson", "jsonl"))
NOT_TEXT = "this actor reads web pages and plain text, not files of this kind"


class _Readable:
    """The content types that are text as they stand: any text/*, and JSON, XML, YAML, feeds."""

    def __contains__(self, content_type) -> bool:
        kind, _, name = content_type.partition("/")
        return (content_type in HTML_TYPES or kind == "text" and bool(name)
                or kind == "application" and (name in _TEXT_KINDS or name.endswith(("+json", "+xml"))))


def _file_title(url: str, text: str, content_type: str) -> str:
    """The first heading of a Markdown file, else the name of the file."""
    for line in text[:4000].split("\n") if is_markdown(content_type, url) else ():
        found = heading(line)
        if found:
            return found[1][:300]
    parts = urlsplit(url)
    return (unquote(posixpath.basename(parts.path.rstrip("/"))) or parts.hostname or "")[:300]


class ReadPage(Actor):
    name = "read-page"
    title = "Page Reader"
    description = ("Read the given pages, without following links: the main text as Markdown, text the page "
                   "hides kept apart, plain text files as they are.")
    reads_noindex = True
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": dict(START_URLS, title="Page URLs", description="http(s) addresses of the pages to read"),
            "wholePage": WHOLE_PAGE,
            "maxBytesPerPage": {"type": "integer", "default": 5_000_000, "minimum": 1024, "maximum": 50_000_000},
            "minIntervalSecs": MIN_INTERVAL,
            "maxConcurrency": CONCURRENCY,
            "render": RENDER,
            "acceptLanguage": ACCEPT_LANGUAGE,
            "waitForSelector": WAIT_FOR,
            "redactPii": REDACT,
        },
    }
    dataset_schema = {
        "fields": shape("url finalUrl status contentType title markdown chars sha256 crawledAt",
                        url=STR, finalUrl=STR, status=INT, contentType=STR, title=STR, description=STR, lang=STR_OR_NULL,
                        canonical=STR_OR_NULL, markdown=STR, chars=INT, sha256=STR, wholePage=BOOL, hiddenText=STR, hiddenBy=STRS,
                        shownByScript=BOOL, foldedChars=INT, transparentChars=INT, invisibleCharacters=INT, noindex=BOOL,
                        rendered=BOOL, usage=USAGE,
                        crawledAt=STR),
        "views": {"overview": {"title": "Overview", "omit": ["markdown", "hiddenText", "usage"]}},
    }

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler(max_bytes=inp["maxBytesPerPage"])
        crawler.read_usage = True
        count = ctx.counts(pages=0, failed=0, leftOut=0, hiddenText=0)

        def fail(url, reason):
            ctx.record_failure(url, reason)
            count.add(failed=1)

        def line(text, size=1000):
            text, taken = one_line(text)
            removed.append(taken)
            return ctx.redact_text(text)[:size]     # masked before it is cut: half an address is not found
        removed = []

        def on_page(res, req, doc):
            if res.excluded:
                count.add(leftOut=1)                # listed in EXCLUDED, with its evidence
                return
            if reason := res.failure:
                fail(req["url"], f"{reason} ({NOT_TEXT})" if reason.startswith("content-type: ") else reason)
                return
            url = res.final_url or req["url"]
            noindex = res.noindex or doc is not None and doc.noindex
            if noindex and ctx.purpose == "search":
                crawler._inc("usageExcluded")
                ctx.record_excluded(url, "usage: search not permitted (the page says noindex)", res.usage)
                count.add(leftOut=1)
                return
            text, taken = clean(doc.markdown if doc is not None else res.text())
            removed[:] = [taken]
            text = ctx.redact_text(text)
            hidden = clean(doc.hidden_text)[0] if doc is not None else ""
            if not text.strip():
                crawler._inc("emptyPages")
                hint = (" (all of it is hidden: see hiddenText)" if hidden else
                        " (page built by scripts? try render)" if doc is not None and not res.rendered else "")
                ctx.log.warning(f"no text on {url}{hint}")
            item = {
                "url": req["url"],
                "finalUrl": url,
                "status": res.status,
                "contentType": res.content_type,
                "title": line(doc.title if doc is not None else _file_title(url, text, res.content_type)),
                "description": line(doc.description) if doc is not None else "",
                "lang": line(doc.lang, 35) if doc is not None else None,
                "canonical": line(doc.canonical, 2000) if doc is not None else None,
                "markdown": text,
                "chars": len(text),
                "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                "rendered": res.rendered,
                "usage": res.usage.to_dict() if res.usage is not None else None,
                "crawledAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            }
            if doc is not None and inp["wholePage"]:
                item["wholePage"] = True
            if hidden:
                item["hiddenText"], item["hiddenBy"] = hidden, sorted(doc.hidden_by)
            if doc is not None and doc.shown_by_script:
                item["shownByScript"] = True
            if doc is not None and doc.folded:
                item["foldedChars"] = doc.folded
            if doc is not None and doc.transparent:
                item["transparentChars"] = doc.transparent
            if sum(removed):
                item["invisibleCharacters"] = sum(removed)
            if noindex:
                item["noindex"] = True
            count.add(pages=ctx.push_data(item), hiddenText=bool(hidden))
            say()

        def say():
            ctx.set_status_message(f"{count['pages']} page(s) read")

        try:
            crawler.crawl(inp["startUrls"], on_page, max_pages=len(inp["startUrls"]), max_depth=0, enqueue_links=False,
                          dedupe=False, accept_types=_Readable(),
                          parse=lambda res: res.page(hidden=True, whole=inp["wholePage"]))
            if count["pages"]:
                say()                       # also when a resumed run had nothing left to do
        finally:
            ctx.set_value("OUTPUT", count)
