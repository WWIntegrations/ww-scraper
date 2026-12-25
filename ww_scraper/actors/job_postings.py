"""job-postings: open positions from the public job-board APIs that companies publish for
exactly this purpose (Greenhouse, Lever) and the list an Ashby job board publishes in its own
page, plus schema.org JobPosting data on any careers page. One normalised record per posting,
filters for keywords, location and remote, and an optional watch list that reports only postings
new since the previous run. The newest postings of all boards come first; a run that is stopped stores
those of the boards it has read. The watch list remembers what was stored, nothing else.
"""
from __future__ import annotations

import collections
import datetime
import hashlib

from ..actor import MIN_INTERVAL, REDACT, Actor
from ..markup import unescape
from ..pii import redact_obj
from ..schema import BOOL, BOOL_OR_NULL, STR, STR_OR_NULL, one_of, shape
from ..storage import MemoryRequestQueue
from ._api import dig, embedded_json, fetch_body, first, get_json, html_to_text, plain, valid_slug
from ._schema_org import by_page, place, things
from .product_catalog import _name, _text, _url

SOURCES = ("greenhouse", "lever", "ashby")
WATCH_KEY = "SEEN"


def _iso(value):
    """ISO 8601 date-time from an ISO string or epoch milliseconds."""
    value = plain(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            ts = value / 1000 if value > 1e11 else value
            return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, OverflowError, OSError):        # no date
            return None
    return value if isinstance(value, str) and value else None


def _names(v):
    """The names of one thing or of several, in one line."""
    return ", ".join(filter(None, map(_name, v if isinstance(v, list) else [v]))) or None


def _remote(*hints):
    text = " ".join(h for h in hints if isinstance(h, str)).lower()
    if not text:
        return None
    return any(w in text for w in ("remote", "zdaln", "telecommute", "anywhere", "home office"))


def greenhouse(item, company):
    loc, url = _text(dig(item, "location", "name")), _text(item.get("absolute_url"))
    return {"source": "greenhouse", "company": company, "id": _text(item.get("id")) or "",
            "title": _text(item.get("title")), "url": url, "applyUrl": url,
            "location": loc, "remote": _remote(loc),
            "department": _names(item.get("departments")), "employmentType": None,
            "salary": None, "postedAt": _iso(first(item.get("first_published"), item.get("updated_at"))),
            "description": html_to_text(item.get("content") or "")}


def lever(item, company):
    def of(*path):
        return _text(dig(item, *path))
    loc = first(of("categories", "location"), _names(dig(item, "categories", "allLocations")))
    low, high, *rest = (of("salaryRange", part) or "" for part in ("min", "max", "currency", "interval"))
    return {"source": "lever", "company": company, "id": of("id") or "",
            "title": of("text"), "url": of("hostedUrl"), "applyUrl": of("applyUrl"),
            "location": loc, "remote": _remote(loc, of("workplaceType")),
            "department": first(of("categories", "department"), of("categories", "team")),
            "employmentType": of("categories", "commitment"),
            "salary": " ".join([f"{low}-{high}", *rest]).strip() if low or high else None,
            "postedAt": _iso(item.get("createdAt")),
            "description": first(of("descriptionPlain"), html_to_text(plain(item.get("description")))) or ""}


def ashby(item, company, teams=None, base="https://jobs.ashbyhq.com"):
    """One posting from the list an Ashby board page embeds (window.__appData.jobBoard)."""
    pid = _text(item.get("id")) or ""
    url = f"{base}/{company}/{pid}" if pid else None
    more = item.get("secondaryLocations")
    places = [item.get("locationName")] + [
        (s.get("locationName") if isinstance(s, dict) else s) for s in (more if isinstance(more, list) else [])]
    loc = "; ".join(filter(None, map(_text, places))) or None
    workplace = _text(item.get("workplaceType"))
    remote = True if workplace and workplace.lower() == "remote" else _remote(loc)
    return {"source": "ashby", "company": company, "id": pid,
            "title": _text(item.get("title")), "url": url, "applyUrl": f"{url}/application" if url else None,
            "location": loc, "remote": remote, "workplaceType": workplace,
            "department": (teams or {}).get(_text(item.get("teamId"))), "employmentType": _text(item.get("employmentType")),
            "salary": _text(item.get("compensationTierSummary")),
            "postedAt": _iso(item.get("publishedDate") or item.get("publishedAt")),
            "description": ""}


def ashby_board(html: str, company: str, base="https://jobs.ashbyhq.com"):
    """Postings from an Ashby board page, or None when the page carries no board data."""
    data = embedded_json(html, "window.__appData")
    board = data.get("jobBoard") if isinstance(data, dict) else None
    posts = board.get("jobPostings") if isinstance(board, dict) else None
    if not isinstance(posts, list):
        return None
    teams = board.get("teams")
    teams = {_text(tm.get("id")): first(_text(tm.get("externalName")), _text(tm.get("name")))
             for tm in (teams if isinstance(teams, list) else []) if isinstance(tm, dict)}
    return [ashby(i, company, teams, base) for i in posts if isinstance(i, dict) and i.get("isListed", True)]


def jobposting(obj, page_url):
    """A schema.org JobPosting object (Google for Jobs format) from any careers page."""
    places = obj.get("jobLocation")
    locs = []
    for p in places if isinstance(places, list) else [places]:
        addr = plain(dig(p, "address"))
        locs.append(", ".join(filter(None, (_name(addr.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry"))))
                    if isinstance(addr, dict) else _text(addr))
    salary = None
    bs = plain(obj.get("baseSalary"))
    if isinstance(bs, dict):
        v = plain(bs.get("value"))
        v = v if isinstance(v, dict) else {"value": v}
        lo, hi = _text(v.get("minValue")), _text(v.get("maxValue"))
        amount = f"{lo}-{hi}" if lo and hi else first(_text(v.get("value")), lo, hi)
        if amount:
            salary = " ".join(filter(None, (amount, _text(bs.get("currency")), _text(v.get("unitText")))))
    loc = "; ".join(filter(None, locs)) or None
    ident = plain(obj.get("identifier"))
    ident = _text(ident.get("value") if isinstance(ident, dict) else ident)
    url = _url(obj.get("url"), page_url) or page_url
    written = obj["url"] if isinstance(obj.get("url"), str) else page_url       # an id is the same in every version
    own = hashlib.sha1(f"{written}|{obj.get('title')}".encode("utf-8", "replace")).hexdigest()[:16]
    company = _names(obj.get("hiringOrganization"))
    # some sites give all their postings one identifier, the number of the company
    return {"source": "schema.org", "key": f"schema.org:{company}:{ident}:{own}" if ident else f"schema.org:{company}:{own}",
            "company": company, "id": ident or own,
            "title": _text(obj.get("title")), "url": url, "applyUrl": url, "location": loc,
            "remote": True if "TELECOMMUTE" in (_names(obj.get("jobLocationType")) or "").upper() else _remote(loc),
            "department": _names(obj.get("occupationalCategory")), "employmentType": _names(obj.get("employmentType")),
            "salary": salary, "postedAt": _iso(obj.get("datePosted")), "validThrough": _iso(obj.get("validThrough")),
            "description": html_to_text(plain(obj.get("description")))}


def _same(key: str) -> str:
    """What makes a posting the same one. Versions up to 1.4 kept the name of a company as the page writes it,
    with its &amp; and spaces."""
    return "".join(unescape(key).split())


class _Seen:
    """The postings a watch has reported in earlier runs."""

    def __init__(self, keys):
        self.keys = {_same(k) for k in keys if isinstance(k, str)} if isinstance(keys, list) else set()
        self.longer = {k.rpartition(":")[0] for k in self.keys}
        self.moved: set = set()             # known from a version that did not tell postings with one identifier apart

    def __contains__(self, job) -> bool:
        key, old = _same(job["key"]), _same(f"{job['source']}:{job.get('company')}:{job['id']}")
        if key not in self.keys and old in self.keys and old not in self.longer:
            self.moved.add(job["key"])
            return True
        return key in self.keys


class JobPostings(Actor):
    name = "job-postings"
    dataset_schema = {
        "fields": shape("source title url company location remote postedAt",
                        source=one_of("greenhouse", "lever", "ashby", "schema.org"), key=STR, isNew=BOOL,
                        company=STR_OR_NULL, id=STR_OR_NULL, title=STR_OR_NULL, url=STR_OR_NULL, applyUrl=STR_OR_NULL,
                        location=STR_OR_NULL, remote=BOOL_OR_NULL, workplaceType=STR_OR_NULL, department=STR_OR_NULL,
                        employmentType=STR_OR_NULL, salary=STR_OR_NULL, postedAt=STR_OR_NULL, validThrough=STR_OR_NULL,
                        description=STR_OR_NULL),
        "views": {"overview": {"title": "Overview", "fields": ["title", "company", "location", "remote", "salary",
                                                                "postedAt", "applyUrl"]}},
    }
    output_schema = {
        "items": {"title": "Postings", "template": "/v2/datasets/{defaultDatasetId}/items"},
        "overview": {"title": "Overview (CSV)", "template": "/v2/datasets/{defaultDatasetId}/items?view=overview&format=csv"},
        "feed": {"title": "Postings as RSS", "template": "/v2/datasets/{defaultDatasetId}/items?format=rss"},
        "summary": {"title": "Summary (OUTPUT)", "template": "/v2/key-value-stores/{defaultKeyValueStoreId}/records/OUTPUT"},
    }
    title = "Job Postings"
    description = ("Open positions from public job boards (Greenhouse, Lever, Ashby) and "
                   "schema.org JobPosting data on careers pages, normalised, filtered, new-only on request.")
    GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content={}"
    LEVER = "https://api.lever.co/v0/postings/{}?mode=json"
    # api.ashbyhq.com answers robots.txt with 401, which this crawler reads as a refusal; the
    # board page on jobs.ashbyhq.com is allowed and embeds the full list of postings
    ASHBY = "https://jobs.ashbyhq.com/{}"
    input_schema = {
        "type": "object",
        "required": ["boards"],
        "properties": {
            "boards": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 200,
                       "title": "Job boards",
                       "description": "greenhouse:<board>, lever:<company>, ashby:<organization>, "
                                      "or a careers page URL (reads its JobPosting data)"},
            "keywords": {"type": "array", "items": {"type": "string"}, "default": [],
                         "description": "Keep postings whose title contains any of these (case-insensitive)"},
            "locations": {"type": "array", "items": {"type": "string"}, "default": [],
                          "description": "Keep postings whose location contains any of these"},
            "remoteOnly": {"type": "boolean", "default": False},
            "includeDescription": {"type": "boolean", "default": False,
                                   "description": "Full description text from Greenhouse, Lever and careers "
                                                  "pages (large boards answer slower; Ashby lists have none)"},
            "maxJobsPerBoard": {"type": "integer", "default": 1000, "minimum": 1, "maximum": 10000},
            "maxPagesPerSite": {"type": "integer", "default": 30, "minimum": 1, "maximum": 1000,
                                "description": "For careers page URLs: pages read on that site"},
            "watchName": {"type": "string", "default": "", "maxLength": 40,
                          "description": "When set, output only postings not seen in earlier runs "
                                         "with the same watch name"},
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    def _board(self, crawler, spec, descriptions: bool):
        source, _, slug = spec.partition(":")
        source = source.lower()
        if source not in SOURCES or not valid_slug(slug):
            raise ValueError(f"{spec!r}: use greenhouse:<board>, lever:<company> or ashby:<organization>")
        if source == "ashby":
            url = self.ASHBY.format(slug)
            body, err = fetch_body(crawler, url, ("text/html", "application/xhtml+xml"))
            if err:
                return url, None, err
            jobs = ashby_board(body.decode("utf-8", "replace"), slug, self.ASHBY.rsplit("/", 1)[0])
            if jobs is None:
                return url, None, "no job board data on the page (wrong organization name?)"
            return url, jobs, None
        if source == "greenhouse":
            # with content=true a large board is several MB; ask for it only when it is wanted
            url = self.GREENHOUSE.format(slug, "true" if descriptions else "false")
        else:
            url = self.LEVER.format(slug)
        data, err = get_json(crawler, url)
        if err:
            return url, None, err
        if source == "lever":
            items = data if isinstance(data, list) else []
        else:
            items = data.get("jobs") if isinstance(data, dict) else None
            items = items if isinstance(items, list) else []
        norm = greenhouse if source == "greenhouse" else lever
        return url, [norm(i, slug) for i in items if isinstance(i, dict)], None

    def _site(self, ctx, crawler, url, take):
        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            page = res.final_url or req["url"]
            found = by_page(things(doc.jsonld, lambda names: "JobPosting" in names),
                            lambda obj: [(None, jobposting(obj, page))], page)
            for _, job in found.own:
                take(job)
            if found.own:
                read.update(map(place, (page, req["url"])))
            listed.extend(job for _, job in found.listed)
            if found.left:
                ctx.log.warning(f"{page}: {found.left} more postings on this page are left out")

        read, listed = set(), []        # what a page lists comes last: the page of a posting says more about it
        sure = False
        try:
            # a queue for every site: in one for all, the pages of the first count for the second as well
            crawler.crawl([url], on_page, max_pages=ctx.input["maxPagesPerSite"], max_depth=2, queue=MemoryRequestQueue())
            sure = True
        finally:
            for job in listed:
                if place(job["url"]) not in read:
                    take(job, sure)

    @staticmethod
    def _store(data) -> str:
        watch = data["watchName"].strip()
        if not all(c.isascii() and (c.isalnum() or c in "-_") for c in watch):
            raise ValueError("watchName: use letters, digits, - and _ only")
        return watch and f"watch-{watch}"

    def memory(self, data):
        return [(self._store(data), WATCH_KEY)] if self._store(data) else []

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler(timeout=90)      # large boards answer slowly
        kw = [k.lower() for k in inp["keywords"] if k.strip()]
        locs = [x.lower() for x in inp["locations"] if x.strip()]
        watch = self._store(inp)
        store = ctx.storage.kv(watch) if watch else None
        seen = _Seen(store.get(WATCH_KEY) if store else [])
        boards = ctx.notes()                # of an earlier part of this run
        keys = {j["key"] for board in boards for j in board["jobs"]}

        def wanted(j) -> bool:
            title, place = (j.get("title") or "").lower(), (j.get("location") or "").lower()
            return ((not kw or any(k in title for k in kw)) and (not locs or any(x in place for x in locs))
                    and (not inp["remoteOnly"] or j.get("remote") is True))

        def take(j, sure=True) -> None:
            board = boards[-1]
            if board["fetched"] >= inp["maxJobsPerBoard"]:
                board["leftOut"] += 1
                return
            board["fetched"] += 1
            key = j.setdefault("key", f"{j['source']}:{j.get('company')}:{j['id']}")
            if key in keys or not wanted(j):
                return
            keys.add(key)
            j["isNew"] = j not in seen
            if watch and not j["isNew"]:
                return
            if not inp["includeDescription"]:
                j.pop("description", None)
            (board["jobs"] if sure else for_now).append(dict(redact_obj(j), key=key) if ctx.redact else j)

        def newest_first(jobs) -> list:
            return sorted(jobs, key=lambda j: j.get("postedAt") or "", reverse=True)

        for_now: list = []              # what a page lists, when the run is stopped before it could read more
        try:
            for spec in ctx.pending(inp["boards"]):
                boards.append({"jobs": [], "fetched": 0, "leftOut": 0, "failed": False})
                if spec.startswith(("http://", "https://")):
                    self._site(ctx, crawler, spec, take)
                else:
                    where, jobs, err = self._board(crawler, spec, inp["includeDescription"])
                    if err:
                        boards[-1]["failed"] = True
                        ctx.record_failure(where, err)
                    for j in jobs or ():
                        take(j)
                ctx.note(boards[-1])
        finally:
            stored = {j["key"] for j in newest_first(j for board in boards for j in board["jobs"]) if ctx.push_data(j)}
            if store and stored | seen.moved:
                store.update(WATCH_KEY, lambda kept: sorted({*(kept or ()), *stored, *seen.moved}))
            if for_now:
                ctx.for_now()
                ctx.push_data(newest_first(for_now))
            of = collections.Counter(j["source"] for j in ctx.dataset.iter_items())
            new = sum(j["isNew"] for j in ctx.dataset.iter_items())
            left = sum(board["leftOut"] for board in boards)
            ctx.set_value("OUTPUT", {
                "boards": len(inp["boards"]), "fetched": sum(board["fetched"] for board in boards), "kept": sum(of.values()),
                "new": new, "failedBoards": sum(board["failed"] for board in boards), "leftOut": left, "bySource": dict(of)})
            if left:
                ctx.set_status_message(f"left out: {left} postings beyond maxJobsPerBoard={inp['maxJobsPerBoard']}")
