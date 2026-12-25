"""usage-rights: what a site says its content may be used for, page by page, with the
statement behind every answer (see ww_scraper/usage.py for the signals that are read).

No page content is stored. "unknown" means the site published nothing on that use; it is
not a permission. The result describes published signals, it is not legal advice."""
from __future__ import annotations

from ..actor import CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, START_URLS, Actor
from ..schema import BOOL, STR, shape
from ..usage import CATEGORIES, FIELDS, PURPOSES


class UsageRights(Actor):
    name = "usage-rights"
    title = "Usage Rights"
    description = ("What a site allows its content to be used for (AI training, AI input, search, text and data "
                   "mining), read from Content-Usage, Content-Signal, TDMRep, noai and robots.txt, with evidence.")
    reads_noindex = True
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPages": {"type": "integer", "default": 10, "minimum": 1, "maximum": 10000,
                         "description": "Signals can differ per page: how many pages to read"},
            "maxDepth": {"type": "integer", "default": 1, "minimum": 0, "maximum": 20},
            "everyAddress": EVERY_ADDRESS,
            "minIntervalSecs": MIN_INTERVAL,
            "maxConcurrency": CONCURRENCY,
            "redactPii": REDACT,
        },
    }
    dataset_schema = {
        "fields": shape(" ".join(("url", "fetched", "evidence", *CATEGORIES)), url=STR, fetched=BOOL, reason=STR, **FIELDS),
        "views": {"overview": {"title": "Overview", "fields": ["url", *CATEGORIES, "fetched"]}},
    }

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler()
        crawler.read_usage = "full"
        count = ctx.counts(pages=0, notFetched=0, signals={},
                           purposes={p: {"allowed": 0, "disallowed": 0, "unknown": 0} for p in PURPOSES})

        def on_page(res, req, doc):
            url = res.final_url or req["url"]
            decision = res.usage
            if decision is None:
                if res.error.startswith(("ssrf:", "host not allowed", "dns:", "network:")):
                    ctx.record_failure(req["url"], res.error)
                    return
                # refused by robots.txt, an error page or not HTML: robots.txt and the
                # headers still say something about the address
                decision = crawler.usage_decision(res)
            fetched = res.ok or res.excluded
            item = {"url": url, "fetched": fetched, **decision.to_dict()}
            if not fetched:
                item["reason"] = res.error or f"HTTP {res.status}"
            count.add(pages=ctx.push_data(item), notFetched=not fetched,
                      signals={e["signal"]: 1 for e in decision.evidence},
                      purposes={purpose: {decision.verdict(category): 1} for purpose, category in PURPOSES.items()})

        try:
            crawler.crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"])
        finally:
            ctx.set_value("OUTPUT", count)
