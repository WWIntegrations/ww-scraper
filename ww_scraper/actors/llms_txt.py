"""llms-txt: check /llms.txt and /llms-full.txt per origin against the llmstxt.org format,
or (mode=generate) crawl the site and draft an llms.txt, saved in the run's key-value
store under 'llms.txt', or 'llms-<host>.txt' when there are several sites.

Format (llmstxt.org): an H1 with the project name (required), an optional blockquote
summary, optional free text, then H2 sections holding Markdown link lists
"- [name](url): notes". A section named "Optional" marks skippable links.
"""
from __future__ import annotations

import collections
import re

from ..actor import EVERY_ADDRESS, MIN_INTERVAL, REDACT, START_URLS, Actor
from ..address import is_web, split
from ..compliance import origin_of
from ..schema import BOOL, BOOL_OR_NULL, INT, STR, many, one_of, shape
from ..storage import MemoryRequestQueue

TEXT_TYPES = ("text/plain", "text/markdown", "text/x-markdown")
CHECKED = shape(
    "title summary sections linkCount issues valid", title=STR, summary=STR, linkCount=INT, valid=BOOL,
    sections=many(shape("name links optional", name=STR, optional=BOOL,
                        links=many(shape("name url notes", name=STR, url=STR, notes=STR)))),
    issues=many(shape("severity message", severity=one_of("error", "warning", "info"), message=STR)))
_ADDRESS = r"(?:[^()\s]|\([^()\s]*\))+"         # Markdown takes brackets in an address when they are in pairs
_LINK = re.compile(rf"^[-*+]\s+\[([^\]]+)\]\(({_ADDRESS})\)(?::\s*(.*))?$")


def validate_llms_txt(text: str) -> dict:
    """Pure function: parse + validate llms.txt content."""
    issues = []

    def add(sev, msg):
        issues.append({"severity": sev, "message": msg})

    out = {"title": "", "summary": "", "sections": [], "linkCount": 0, "issues": issues}
    text = text.lstrip("\ufeff")          # Yoast and All in One SEO write a UTF-8 BOM
    if text.lstrip()[:1] == "<":
        add("error", "content looks like HTML, not Markdown (soft 404 / SPA fallback?)")
        out["valid"] = False
        return out
    lines = text.splitlines()
    nonempty = [ln for ln in lines if ln.strip()]
    if not nonempty or not re.match(r"^#\s+\S", nonempty[0]):
        add("error", "first line must be an H1 ('# Project name')")
    h1s = [ln for ln in lines if re.match(r"^#\s+\S", ln)]
    if h1s:
        out["title"] = h1s[0][1:].strip()
    if len(h1s) > 1:
        add("warning", f"{len(h1s)} H1 headings (expected exactly one)")
    quote = []
    seen_h1 = False
    for ln in lines:
        if re.match(r"^#\s", ln):
            seen_h1 = True
            continue
        if not seen_h1:
            continue
        if ln.startswith(">"):
            quote.append(ln.lstrip("> ").strip())
        elif quote or ln.startswith("#"):
            break
    out["summary"] = " ".join(quote)
    if not out["summary"]:
        add("info", "no blockquote summary after the H1")
    current = None
    for ln in lines:
        s = ln.strip()
        if s.startswith("## "):
            current = {"name": s[3:].strip(), "links": [], "optional": s[3:].strip().lower() == "optional"}
            out["sections"].append(current)
            continue
        if current is None or not s:
            continue
        if s[:1] in "-*+":
            m = _LINK.match(s)
            if not m:
                add("warning", f"list item is not a link entry: {s[:80]}")
                continue
            name, url, notes = m.group(1), m.group(2), (m.group(3) or "").strip()
            if not is_web(url) and not url.startswith("/"):
                add("warning", f"link URL is not absolute http(s): {url[:80]}")
            current["links"].append({"name": name, "url": url, "notes": notes})
    for sec in out["sections"]:
        if not sec["links"]:
            add("warning", f"section '{sec['name']}' has no links")
    out["linkCount"] = sum(len(s["links"]) for s in out["sections"])
    if not out["sections"]:
        add("info", "no H2 sections with link lists")
    out["valid"] = not any(i["severity"] == "error" for i in issues)
    return out


def build_llms_txt(site_title: str, summary: str, pages: list) -> str:
    """Draft llms.txt from crawled pages [{url, title, description}], grouped by the first
    path segment."""
    groups: dict = {}
    for p in pages:
        seg = split(p["url"]).path.strip("/").split("/")[0]
        groups.setdefault(seg, []).append(p)
    lines = [f"# {site_title or 'Site'}", ""]
    if summary:
        lines += [f"> {summary}", ""]
    for seg in sorted(groups, key=lambda s: (s != "", s)):
        lines.append(f"## {seg.replace('-', ' ').title() if seg else 'Main'}")
        lines.append("")
        for p in groups[seg]:
            url = p["url"]
            if not re.fullmatch(_ADDRESS, url):
                url = url.replace("(", "%28").replace(")", "%29")
            entry = f"- [{(p['title'] or url).replace(']', ')')}]({url})"
            if p.get("description"):
                entry += f": {p['description']}"
            lines.append(entry)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _names(origins: list) -> dict:
    """{origin: the record its draft is kept in}"""
    if len(origins) == 1:
        return {origins[0]: "llms.txt"}
    hosts = collections.Counter(split(origin).hostname for origin in origins)
    whole = [origin if hosts[split(origin).hostname] > 1 else split(origin).hostname for origin in origins]
    return {origin: f"llms-{re.sub('[^A-Za-z0-9.]+', '-', name)}.txt" for origin, name in zip(origins, whole)}


class LlmsTxt(Actor):
    name = "llms-txt"
    title = "llms.txt Checker / Generator"
    description = "Validate /llms.txt and /llms-full.txt (llmstxt.org) or draft one from a crawl."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "mode": {"type": "string", "enum": ["check", "generate"], "default": "check"},
            "maxPages": {"type": "integer", "default": 30, "minimum": 1, "maximum": 1000},
            "maxDepth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 10},
            "everyAddress": EVERY_ADDRESS,
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        "origin llmsTxt", origin=STR, mode=one_of("generate"), pages=INT, key=STR, check=CHECKED,
        # what was found at /llms.txt; with mode=generate the text that was written
        llmsTxt={"type": ["object", "string"], "required": ["url", "status", "present"], "properties": {
            "url": STR, "status": INT, "contentType": STR, "present": BOOL_OR_NULL, "empty": BOOL, "error": STR,
            **CHECKED["properties"]}},
        llmsFullTxt=shape("url status present bytes words", url=STR, status=INT, present=BOOL, bytes=INT, words=INT))}

    def run(self, ctx):
        crawler = ctx.crawler(max_bytes=10 * 1024 * 1024)
        origins = list(dict.fromkeys(origin_of(u) for u in ctx.input["startUrls"]))
        if ctx.input["mode"] == "generate":
            return self._generate(ctx, crawler, origins)
        for origin in ctx.pending(origins):
            item = {"origin": origin}
            res = crawler.fetch(origin + "/llms.txt", accept_types=None)
            html_soft404 = res.content_type.startswith("text/html")
            empty = res.ok and not res.text().strip("\ufeff \t\r\n")
            item["llmsTxt"] = {"url": origin + "/llms.txt", "status": res.status,
                               "contentType": res.content_type,
                               # an empty 200 answer is not a published llms.txt
                               "present": res.ok and not html_soft404 and not empty,
                               "empty": empty}
            if res.blocked or (res.error and not res.status):
                # not checked (robots.txt, SSRF guard, network): unknown, not "absent"
                item["llmsTxt"]["present"] = None
                item["llmsTxt"]["error"] = res.error
            if res.ok:
                item["llmsTxt"].update(validate_llms_txt(res.text()))
            full = crawler.fetch(origin + "/llms-full.txt", accept_types=None)
            item["llmsFullTxt"] = {"url": origin + "/llms-full.txt", "status": full.status,
                                   "present": full.ok and not full.content_type.startswith("text/html"),
                                   "bytes": len(full.body) if full.ok else 0,
                                   "words": len(full.text().split()) if full.ok else 0}
            ctx.push_data(item)

    def _generate(self, ctx, crawler, origins):
        names = _names(origins)
        for origin in ctx.pending(origins):
            pages, home = [], {}

            def on_page(res, req, doc):
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                if doc is None:
                    return
                entry = {"url": res.final_url, "title": doc.title, "description": doc.description}
                if req.get("depth", 0) == 0 and not home:
                    home.update(entry, site=doc.site_name)
                pages.append(entry)

            starts = [u for u in ctx.input["startUrls"] if origin_of(u) == origin]
            crawler.crawl(starts, on_page, max_pages=ctx.input["maxPages"],
                          max_depth=ctx.input["maxDepth"], queue=MemoryRequestQueue())
            if not pages:
                ctx.log.warning(f"{origin}: no page to list, so there is no draft")
                continue
            text = build_llms_txt(home.get("site") or home.get("title", ""),
                                  home.get("description", ""), pages)
            text = ctx.redact_text(text)
            ctx.set_value(names[origin], text, "text/markdown; charset=utf-8")
            ctx.push_data({"origin": origin, "mode": "generate", "pages": len(pages),
                           "key": names[origin], "llmsTxt": text, "check": validate_llms_txt(text)})
