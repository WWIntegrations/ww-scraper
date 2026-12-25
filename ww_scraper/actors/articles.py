"""articles: news and blog articles a site publishes as schema.org data (Article,
NewsArticle, BlogPosting and their subtypes, the markup news search and readers rely on),
with Open Graph article tags as a fallback. One item per article: headline, authors as
the byline names them, publisher, dates, section, keywords, language and image; the body
as Markdown only when asked for. Records missing what article rich results need are
flagged in `issues`.
"""
from __future__ import annotations

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor)
from ..schema import BOOL, BOOL_OR_NULL, INT_OR_NULL, STR, STR_OR_NULL, STRS, one_of, shape
from ..schema_types import type_names
from ._api import first, html_to_text, plain
from ._schema_org import Once, Things, by_page, date, days, is_here, odd_dates, place, site, things
from .product_catalog import _int, _name, _text, _url
from .website_content_crawler import hidden_part

ARTICLE_TYPES = {"Article", "NewsArticle", "BlogPosting", "Report", "ScholarlyArticle", "TechArticle",
                 "AnalysisNewsArticle", "OpinionNewsArticle", "ReportageNewsArticle", "ReviewNewsArticle",
                 "BackgroundNewsArticle", "AskPublicNewsArticle", "LiveBlogPosting", "SatiricalArticle",
                 "AdvertiserContentArticle", "MedicalScholarlyArticle", "APIReference"}
DATE = {"type": "string", "editor": "datepicker", "default": "",
        "description": "Only articles published on or after this day (YYYY-MM-DD)"}


def _names(v) -> list:
    items = v if isinstance(v, list) else [v] if v else []
    out = []
    for x in items:
        n = _name(x)
        if isinstance(n, str) and n.strip() and n.strip() not in out:
            out.append(n.strip())
    return out


def _keywords(v) -> list:
    v = v if isinstance(v, list) else plain(v)
    if isinstance(v, str):
        return [k.strip() for k in v.split(",") if k.strip()]
    if isinstance(v, list):
        return [k.strip() for k in v if isinstance(k, str) and k.strip()]
    return []


def _bool(v):
    v = plain(v)
    return v if isinstance(v, bool) else {"true": True, "false": False}.get(v.strip().lower()) if isinstance(v, str) else None


def article(obj: dict, page_url: str, lang=None) -> dict:
    types = [t for t in type_names(obj) if t in ARTICLE_TYPES]
    section, language = obj.get("articleSection"), plain(obj.get("inLanguage"))
    rec = {
        "url": first(_url(obj.get("url"), page_url), _url(obj.get("mainEntityOfPage"), page_url), page_url),
        "pageUrl": page_url,
        "type": types[0] if types else "Article",
        "headline": first(_text(obj.get("headline")), _name(obj.get("name"))),
        "description": html_to_text(plain(obj.get("description")), limit=1000) or None,
        "authors": _names(obj.get("author")),
        "publisher": _name(obj.get("publisher")),
        "datePublished": date(obj.get("datePublished")),
        "dateModified": date(obj.get("dateModified")),
        "section": ", ".join(filter(None, map(_name, section if isinstance(section, list) else [section]))) or None,
        "keywords": _keywords(obj.get("keywords")),
        "language": first(language if isinstance(language, str) else None, lang),
        "image": _url(obj.get("image"), page_url),
        "wordCount": _int(obj.get("wordCount")),
        "isAccessibleForFree": _bool(obj.get("isAccessibleForFree")),
        "source": "json-ld",
    }
    return rec


def _from_og(doc, page_url) -> dict | None:
    og = doc.og or {}
    if og.get("og:type") != "article":
        return None
    author = og.get("article:author")
    return {"url": first(_url(og.get("og:url"), page_url), page_url), "pageUrl": page_url, "type": "Article",
            "headline": first(og.get("og:title"), doc.title), "description": og.get("og:description"),
            "authors": [author] if isinstance(author, str) and not author.startswith("http") else [],
            "publisher": og.get("og:site_name"), "datePublished": date(og.get("article:published_time")),
            "dateModified": date(og.get("article:modified_time")), "section": og.get("article:section"),
            "keywords": _keywords(og.get("article:tag")), "language": doc.lang, "image": _url(og.get("og:image"), page_url),
            "wordCount": None, "isAccessibleForFree": None, "source": "open-graph"}


def _issues(rec) -> list:
    out = []
    for key, what in (("headline", "headline"), ("datePublished", "datePublished"), ("image", "image")):
        if not rec[key]:
            out.append(f"no {what}")
    if not rec["authors"]:
        out.append("no author")
    if rec["headline"] and len(rec["headline"]) > 110:
        out.append("headline longer than 110 characters")
    return out + odd_dates(rec, "datePublished", "dateModified")


def _keys(rec: dict, canonical: str) -> list:
    """What makes an article the same one, for ctx.first_time(). An address that is not the one of the page counts only
    together with the headline: on some sites every article names the home page as its own."""
    here, title = is_here(rec["url"], rec["pageUrl"]), rec["headline"]
    keys = [["url", place(rec["url"]), title]]
    if canonical:                                   # the only article of its page: also under another address of it
        keys += [["url", place(canonical), title], *([["url", place(rec["url"])]] if here else [])]
    elif here:                                      # one of several on a page, without an address of its own
        keys = [["on", place(rec["url"]), title, rec["datePublished"], rec["description"]]]
    if title and rec["datePublished"]:
        keys.append(["text", site(rec["pageUrl"]), title, rec["datePublished"]])
    return keys


def articles_in(doc, page_url) -> Things:
    """The articles of a page, as by_page() gives them."""
    found = by_page(things(doc.jsonld, lambda names: not ARTICLE_TYPES.isdisjoint(names)),
                    lambda obj: [(None, article(obj, page_url, doc.lang))], page_url)
    if not found.own and (og := _from_og(doc, page_url)):
        found.own.append((None, og))
    canonical = (doc.canonical or page_url) if len(found.own) == 1 else ""
    for rows, address in ((found.own, canonical), (found.listed, "")):
        for i, (_, rec) in enumerate(rows):
            rec["issues"] = _issues(rec)
            rows[i] = _keys(rec, address), rec
    return found


def articles_on_page(doc, page_url) -> list:
    found = articles_in(doc, page_url)
    return [rec for _, rec in found.own + found.listed]


class Articles(Actor):
    name = "articles"
    title = "Articles"
    description = ("News and blog articles from the schema.org data a site publishes: headline, byline, "
                   "dates, section, keywords; optional body as Markdown.")
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPages": {"type": "integer", "default": 100, "minimum": 1, "maximum": 20000},
            "maxDepth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 20},
            "publishedAfter": DATE,
            "includeText": {"type": "boolean", "default": False,
                            "description": "Also store the text of the article as Markdown: without the headline, the "
                                           "byline, the date and the captions of pictures. Of a page with several "
                                           "articles it is the main content of the page."},
            "includeGlobs": {"type": "array", "items": {"type": "string"}, "default": []},
            "excludeGlobs": {"type": "array", "items": {"type": "string"},
                             "default": ["*/tag/*", "*/author/*", "*/login*", "*/account*", "*?*replytocom=*"]},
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
    dataset_schema = {
        "fields": shape("url headline authors issues",
                      url=STR, pageUrl=STR, type=STR, headline=STR_OR_NULL, description=STR_OR_NULL, authors=STRS,
                      publisher=STR_OR_NULL, datePublished=STR_OR_NULL, dateModified=STR_OR_NULL, section=STR_OR_NULL,
                      keywords=STRS, language=STR_OR_NULL, image=STR_OR_NULL, wordCount=INT_OR_NULL,
                      isAccessibleForFree=BOOL_OR_NULL, source=one_of("json-ld", "open-graph"), markdown=STR,
                      hiddenText=STR, hiddenBy=STRS, shownByScript=BOOL, issues=STRS),
        "views": {"overview": {"title": "Overview", "fields": ["datePublished", "headline", "authors", "section", "url"],
                               "desc": True}},
    }

    def run(self, ctx):
        inp = ctx.input
        after = inp["publishedAfter"]
        count = ctx.counts(pages=0, articles=0, onlyInLists=0, skippedOlder=0, skippedUndated=0, duplicates=0, leftOut=0,
                           withIssues=0, types={})

        def store(found, doc=None) -> int:
            items = []
            for rec in found:
                day = days(rec["datePublished"])
                if after and not rec["datePublished"]:
                    count.add(skippedUndated=1)
                elif after and day and day[1] < after:
                    count.add(skippedOlder=1)
                else:
                    if inp["includeText"] and doc is not None:
                        rec.update(markdown=doc.markdown, **hidden_part(ctx, doc))
                    count.add(types={rec["type"]: 1}, withIssues=bool(rec["issues"]))
                    items.append(rec)
            stored = ctx.push_data(items)
            count.add(articles=stored)
            say()
            return stored

        def say():
            ctx.set_status_message(f"{count['articles']} articles from {count['pages']} pages")

        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            count.add(pages=1)
            page = res.final_url or req["url"]
            found = articles_in(doc, page)
            if len(found.own) == 1:
                doc.markdown = doc.article or doc.markdown
            once.page(found, (page, req["url"]), doc)

        with Once(ctx, count, store) as once:
            ctx.crawler().crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"],
                                include=inp["includeGlobs"] or None, exclude=inp["excludeGlobs"] or None,
                                parse=lambda res: res.page(hidden=inp["includeText"], article=inp["includeText"]))
        if count["articles"]:
            say()                           # also when a resumed run had nothing left to do
