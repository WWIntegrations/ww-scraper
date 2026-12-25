"""link-checker: crawl a site, collect its links (and image sources), and report broken
links and redirect chains. External links are checked too (robots.txt and rate limits
apply to every host), unless checkExternal is false.

The links are checked when the crawl is over, when it is known on which pages they stand. A run that is
stopped before that stores what it knows of the pages it has read."""
from __future__ import annotations

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor)
from ..compliance import origin_of
from ..schema import BOOL, INT, STR, STRS, many, shape

MOST_PAGES = 5          # named for a link, the first ones it was found on


def _link_item(url, res):
    chain = [{"url": r["url"], "status": r["status"]} for r in res.redirects]
    unchecked = res.blocked
    broken = (not unchecked) and (bool(res.error and not res.status) or res.status >= 400)
    return {
        "url": url,
        "status": res.status,
        "finalUrl": res.final_url,
        "redirectChain": chain,
        "redirectHops": len(chain),
        "broken": broken,
        "unchecked": unchecked,
        "error": res.error if (res.error and not res.error.startswith("content-type")) else "",
    }


class LinkChecker(Actor):
    name = "link-checker"
    title = "Link Checker"
    description = "Find broken links and redirect chains across a site."
    reads_noindex = True
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPages": {"type": "integer", "default": 50, "minimum": 1, "maximum": 10000},
            "maxDepth": {"type": "integer", "default": 3, "minimum": 0, "maximum": 20},
            "maxLinks": {"type": "integer", "default": 1000, "minimum": 1, "maximum": 100000},
            "checkExternal": {"type": "boolean", "default": True},
            "includeImages": {"type": "boolean", "default": True},
            "onlyProblems": {"type": "boolean", "default": False},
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
        "url status finalUrl redirectChain redirectHops broken unchecked error internal foundOn",
        url=STR, status=INT, finalUrl=STR, redirectChain=many(shape("url status", url=STR, status=INT)), redirectHops=INT,
        broken=BOOL, unchecked=BOOL, error=STR, internal=BOOL, foundOn=STRS)}

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler()
        origins = {origin_of(u) for u in inp["startUrls"]}
        # url -> the first pages it was found on; the start pages come first, they are read in any case
        found: dict = {u.partition("#")[0]: [] for u in inp["startUrls"]}
        checked: dict = {}     # url -> what the crawl saw there itself

        def learn(page):
            checked[page["item"]["url"]] = page["item"]
            origins.update(page["origins"])
            for link in page["links"]:
                found.setdefault(link, []).append(page["url"])

        def on_page(res, req, doc):
            page = {"url": res.final_url or req["url"], "origins": [], "links": [],
                    "item": _link_item(req["url"].partition("#")[0], res)}
            if doc is not None:
                if req.get("depth", 0) == 0 and res.final_url:
                    page["origins"] = [origin_of(res.final_url)]
                targets = [] if doc.nofollow or res.nofollow else [link["url"] for link in doc.links]
                if inp["includeImages"]:
                    targets += [im["src"] for im in doc.images]
                page["links"] = [t for t in dict.fromkeys(t.partition("#")[0] for t in targets)
                                 if len(found.get(t, ())) < MOST_PAGES]
            learn(page)
            ctx.note(page)

        def store(url):
            item = checked.get(url) or _link_item(url, crawler.fetch(url, accept_types=None, read_body=False))
            if not inp["onlyProblems"] or item["broken"] or item["redirectHops"] > 1:
                ctx.push_data(dict(item, internal=origin_of(url) in origins, foundOn=found[url]))
            ctx.note([item["broken"], item["unchecked"], item["redirectHops"] > 1])

        def links():
            """The links to check, and how many more there are."""
            urls = [u for u in found if inp["checkExternal"] or origin_of(u) in origins]
            return urls[:inp["maxLinks"]], len(urls[inp["maxLinks"]:])

        for page in ctx.notes():
            if isinstance(page, dict):          # of an earlier part of this run
                learn(page)
        try:
            crawler.crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"])
            for url in ctx.pending(links()[0]):
                store(url)
        except BaseException:
            ctx.for_now()               # the pages that were not read may link to them as well
            for url in ctx.pending([u for u in links()[0] if u in checked], stop=False):
                store(url)
            raise
        finally:
            left = links()[1]
            flags = [note for note in ctx.notes() if isinstance(note, list)]
            ctx.set_value("OUTPUT", {"checked": len(flags), "broken": sum(b for b, _, _ in flags),
                                     "redirectChains": sum(c for _, _, c in flags),
                                     "unchecked": sum(u for _, u, _ in flags), "linksLeftOut": left})
            if left:
                ctx.set_status_message(f"left out: {left} links beyond maxLinks={inp['maxLinks']}")
