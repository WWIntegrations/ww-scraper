"""robots-audit: read each origin's robots.txt the way ww-scraper itself obeys it (RFC 9309)
and report the groups, which group applies to a given crawler, Crawl-delay, sitemaps and
the decision (with the winning rule) for every test path."""
from __future__ import annotations

from ..actor import MIN_INTERVAL, REDACT, START_URLS, Actor
from ..address import absolute
from ..compliance import USER_AGENT, origin_of
from ..schema import BOOL, INT, NUM_OR_NULL, STR, STR_OR_NULL, STRS, many, one_of, shape


class RobotsAudit(Actor):
    name = "robots-audit"
    title = "Robots.txt Audit"
    description = "Explain a site's robots.txt: groups, applied rules, sitemaps, per-path decisions."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "testPaths": {"type": "array", "items": {"type": "string"}, "default": ["/"],
                          "maxItems": 200, "description": "Paths to evaluate against the rules"},
            "userAgents": {"type": "array", "items": {"type": "string"}, "default": [],
                           "maxItems": 20,
                           "description": "Extra crawler tokens to evaluate (ww-scraper is always included)"},
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        "origin robotsUrl status httpStatus sitemaps groups ignoredLines decisions crawlDelay",
        origin=STR, robotsUrl=STR, status=one_of("ok", "missing", "denied", "unreachable", "network-error"),
        httpStatus=INT, sitemaps=STRS, ignoredLines=INT, crawlDelay=NUM_OR_NULL,
        groups=many(shape("userAgents allow disallow crawlDelay", userAgents=STRS, allow=STRS, disallow=STRS,
                          crawlDelay=NUM_OR_NULL,
                          usage=many(shape("signal path value", signal=STR, path=STR, value=STR)))),
        decisions=many(shape("userAgent path allowed group rule pattern", userAgent=STR, path=STR, allowed=BOOL,
                             group=STR_OR_NULL, rule=STR, pattern=STR)))}

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler()
        agents = [USER_AGENT] + [a for a in inp["userAgents"] if a.strip()]
        try:
            for origin in ctx.pending(sorted({origin_of(u) for u in inp["startUrls"]})):
                self._site(ctx, crawler, agents, origin)
        finally:
            notes = ctx.notes()
            ctx.set_value("OUTPUT", {"origins": len(notes), "withRobots": sum(has for has, _ in notes),
                                     "blockedForUs": sum(blocked for _, blocked in notes)})

    @staticmethod
    def _site(ctx, crawler, agents, origin) -> None:
        entry = crawler.robots.get(origin + "/")
        rules, blocked = entry.parser, 0
        item = {"origin": origin, "robotsUrl": origin + "/robots.txt", "status": entry.status,
                "httpStatus": entry.http_status, "sitemaps": entry.sitemaps,
                "groups": rules.describe() if rules is not None else [],
                "ignoredLines": rules.ignored_lines if rules is not None else 0, "decisions": []}
        for agent in agents:
            token = agent.strip().split("/")[0]
            for path in ctx.input["testPaths"]:
                url = absolute(origin + "/", path)
                if origin_of(url) != origin:        # an address of another site, which has its own rules
                    ctx.log.warning(f"{path} is not on {origin}")
                    continue
                if rules is not None:
                    d = rules.decide(agent, url)
                else:
                    d = {"allowed": entry.status == "missing", "group": None,
                         "rule": f"robots.txt {entry.status}", "pattern": ""}
                item["decisions"].append(dict(d, userAgent=token, path=path))
                blocked += agent is USER_AGENT and not d["allowed"]
        item["crawlDelay"] = entry.crawl_delay()
        ctx.push_data(item)
        ctx.note([rules is not None, blocked])
