"""media-collector: the v0.1 source collectors (Openverse, Wikimedia, Pexels, Met) as an
actor. Official APIs only; each result is live-verified, where the robots.txt of its host allows
the download, and carries its license."""
from __future__ import annotations

from ..actor import MIN_INTERVAL, REDACT, Actor
from ..schema import INT, STR, STRS, shape
from ..sources import SOURCES
from ..sources.base import notes


class MediaCollector(Actor):
    name = "media-collector"
    replayable = False
    usage_gate = False           # reads source APIs directly; every item carries its licence
    title = "Media Collector"
    description = "Search licensed media via official APIs; every item is live-verified."
    input_schema = {
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 300},
            "sources": {"type": "array", "items": {"type": "string", "enum": list(SOURCES)},
                        "default": [], "description": "default: all sources"},
            "limit": {"type": "integer", "default": 12, "minimum": 1, "maximum": 50},
            "verify": {"type": "boolean", "default": True},
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        "source title page url license", source=STR, title=STR, page=STR, url=STR, thumbnail=STR, author=STR,
        author_url=STR, license=STR, license_url=STR, tags=STRS, description=STR, width=INT, height=INT,
        content_type=STR, verified_at=STR, attribution=STR)}

    def run(self, ctx):
        unknown = [s for s in ctx.input["sources"] if s not in SOURCES]
        if unknown:
            raise ValueError(f"unknown sources: {', '.join(unknown)}")
        report = {}
        try:
            self._collect(ctx, report)
        finally:
            ctx.set_value("OUTPUT", {"query": ctx.input["query"], "items": ctx.stats["items"], "sources": report})

    def _collect(self, ctx, report):
        from .. import search  # late import: ww_scraper/__init__ imports the actor layer lazily

        inp = ctx.input
        items = search(inp["query"], sources=inp["sources"] or None, limit=inp["limit"], verify=inp["verify"],
                       session=self._session(ctx), report=report, on_item=lambda item: ctx.push_data([item.to_dict()]))
        for line in notes(report):
            ctx.log.warning(line)
        ran = [n for n, r in report.items() if not r.get("skipped")]
        failed = [n for n in ran if report[n].get("error")]
        if failed and failed == ran:
            raise RuntimeError("every source failed: " + "; ".join(f"{n}: {report[n]['error']}" for n in failed))
        if failed:
            ctx.set_status_message(f"{len(failed)} of {len(ran)} sources failed: {', '.join(failed)}")
        elif not items and (why := "; ".join(notes(report))):
            ctx.set_status_message(f"nothing stored: {why}")
        ctx.log.info(f"{len(items)} item(s) collected")

    @staticmethod
    def _session(ctx):
        """That of the run, for requests that do not go through its crawler."""
        limiter = ctx.session.limiter
        limiter.min_interval = max(0 if ctx.allow_loopback else 1.0, ctx.input["minIntervalSecs"])
        limiter.before = ctx.check_abort                # a used-up budget ends the run before the next request

        def answered(answer, **_):
            ctx.stats["addresses"] += not (answer.is_redirect or answer.url.endswith("/robots.txt"))
        ctx.session.hooks["response"].append(answered)
        return ctx.session
