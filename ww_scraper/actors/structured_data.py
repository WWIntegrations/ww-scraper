"""structured-data: per page, the machine-readable data a site publishes about itself:
JSON-LD objects (flattened out of @graph), Open Graph and Twitter card tags. Reports the
JSON-LD blocks that failed to parse and the schema.org types missing a name."""
from __future__ import annotations

import collections

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor)
from ..schema import OBJ, STR, STRS, many, shape
from ..schema_types import type_names
from ._schema_org import MAX_OBJECTS_PER_PAGE, flatten_jsonld, top_level  # noqa: F401 - flatten_jsonld was made here


class StructuredData(Actor):
    name = "structured-data"
    title = "Structured Data Extractor"
    description = "Extract JSON-LD, microdata, Open Graph and Twitter card data from each page."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPages": {"type": "integer", "default": 50, "minimum": 1, "maximum": 10000},
            "maxDepth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 20},
            "onlyWithData": {"type": "boolean", "default": False,
                             "description": "Skip pages that publish no structured data"},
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
        "url finalUrl title jsonLd jsonLdTypes microdata openGraph twitter issues", url=STR, finalUrl=STR, title=STR,
        jsonLd=many(OBJ), jsonLdTypes=STRS, microdata=many(OBJ), openGraph=OBJ, twitter=OBJ, issues=STRS)}

    def run(self, ctx):
        inp = ctx.input
        count = ctx.counts(pages=0, withJsonLd=0, withMicrodata=0, jsonLdErrors=0, types={})

        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            every = top_level(doc.jsonld)
            objects, issues = every[:MAX_OBJECTS_PER_PAGE], []
            for o in objects:
                if type_names(o) and not (o.get("name") or o.get("headline") or o.get("@id")):
                    issues.append(f"{'/'.join(type_names(o))}: no name, headline or @id")
            if doc.jsonld_errors:
                issues.append(f"{doc.jsonld_errors} JSON-LD block(s) are not valid JSON")
            if len(every) > len(objects):
                issues.append(f"{len(every) - len(objects)} more JSON-LD objects are left out")
            count.add(pages=1, withJsonLd=bool(objects), withMicrodata=bool(doc.microdata), jsonLdErrors=doc.jsonld_errors,
                      types=collections.Counter(t for o in objects for t in type_names(o)))
            if inp["onlyWithData"] and not (objects or doc.microdata or doc.og or doc.twitter):
                return
            ctx.push_data({"url": req["url"], "finalUrl": res.final_url, "title": doc.title,
                           "jsonLd": objects, "jsonLdTypes": doc.jsonld_types, "microdata": doc.microdata,
                           "openGraph": doc.og, "twitter": doc.twitter, "issues": issues})

        try:
            ctx.crawler().crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"])
        finally:
            ctx.set_value("OUTPUT", count)
