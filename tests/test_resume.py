"""A run whose process is gone, or that is asked to stop, at whatever moment, and that is resumed gives what it would
have given without that: every record, and every record once."""
import collections
import functools
import json
import os
import re
import threading

import pytest
from fake_browser import FakeBrowser
from raw_site import RawSite, answer

from ww_scraper import render
from ww_scraper import storage as storage_module
from ww_scraper.actor import RunContext, execute_run, prepare_run, run_actor
from ww_scraper.actors.job_postings import JobPostings
from ww_scraper.actors.package_info import PackageInfo
from ww_scraper.storage import Storage

EVERY_WRITE = bool(os.environ.get("WW_SCRAPER_TEST_EVERY_WRITE"))       # slow: 8 moments for each actor otherwise


def page(title, *links, head="", text="") -> bytes:
    anchors = "".join(f'<li><a href="{u}">{u}</a></li>' for u in links)
    return answer(body=f"<html><head><title>{title}</title>{head}</head><body><main><h1>{title}</h1><p>Text of {title}. {text}"
                       f"</p><ul>{anchors}</ul></main></body></html>".encode())


def ld(*things) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps({"@context": "https://schema.org", **t})}</script>'
                   for t in things)


def job(n, **more):
    return {"@type": "JobPosting", "title": f"Job {n}", "datePosted": f"2026-11-{n:02d}", "identifier": f"J-{n}",
            "hiringOrganization": {"@type": "Organization", "name": "Firm"}, **more}


def product(n):
    return {"@type": "Product", "name": f"Product {n}", "sku": f"S-{n}",
            "offers": {"@type": "Offer", "price": f"{n}.50", "priceCurrency": "EUR", "availability": "InStock"}}


def article(n):
    return {"@type": "Article", "headline": f"Article {n}", "datePublished": f"2026-10-{n:02d}"}


def event(n):
    return {"@type": "Event", "name": f"Event {n}", "startDate": f"2030-10-{n:02d}T18:00:00+01:00",
            "location": {"@type": "Place", "name": "Hall"}}


def everything(n) -> str:
    return ld(product(n), article(n), event(n), job(n))


def overview(**pages) -> str:
    """A page that lists things and says less about them than their own pages do."""
    said = ("@type", "name", "headline", "title", "startDate", "url")
    short = [{k: v for k, v in {**thing(n), "url": "/" + there}.items() if k in said}
             for there, n in pages.items() for thing in (product, article, event, job)]
    return ld({"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": thing} for thing in short]})


FEED = ("<rss version='2.0'><channel><title>News {0}</title>" + "".join(
    f"<item><title>Entry {{0}}-{n}</title><link>/n/{{0}}/{n}</link><guid>{{0}}-{n}</guid></item>" for n in range(3))
    + "</channel></rss>")
PAGES = {
    "/": page("Home", "/a", "/b", "/old", "/missing", head='<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
              '<link rel="alternate" type="application/rss+xml" href="/feed2.xml">' + overview(a=1, b1=5, never_read=9)),
    "/a": page("A", "/a1", "/a2", "/", head=everything(1)),
    "/a1": page("A1", "/a2", "/b1", head=everything(2)),
    "/a2": page("A2", "/a1", head=everything(3)),
    "/b": page("B", "/b1", "/b2?x=1", "/a", "/b2", head=everything(4)),
    "/b1": page("B1", "/b2?x=1", "/missing", head=everything(5)),
    "/b2": page("B2", "/", head='<link rel="canonical" href="/b2">' + everything(6)),       # read as /b2?x=1 first
    "/old": answer(301, b"", Location="/a"),
    "/missing": answer(404, b"nothing"),
    "/sitemap.xml": answer(body=b"<sitemapindex><sitemap><loc>/map1.xml</loc></sitemap><sitemap><loc>/map2.xml</loc></sitemap>"
                           b"</sitemapindex>", ctype="application/xml"),
    "/robots.txt": answer(body=b"User-agent: *\nDisallow: /private\n", ctype="text/plain"),
    "/feed.xml": answer(body=FEED.format(1).encode(), ctype="application/rss+xml"),
    "/feed2.xml": answer(body=FEED.format(2).encode(), ctype="application/rss+xml"),
    "/llms.txt": answer(body=b"# Firm\n\n> A firm.\n\n## Docs\n\n- [A](/a): the first\n", ctype="text/plain"),
    "/firm/": page("Firm", "/firm/kontakt", text="biuro@firm.example"),
    "/firm/kontakt": page("Kontakt", text="sprzedaz@firm.example, +48 58 123 45 67"),
    "/firm2/": page("Second firm", "/firm2/kontakt", text="info@second.example"),
    "/firm2/kontakt": page("Kontakt 2", text="kontakt@second.example"),
    "/gh": answer(body=json.dumps({"jobs": [
        {"id": n, "title": f"Engineer {n}", "absolute_url": f"https://boards.example/{n}", "location": {"name": "Remote"},
         "updated_at": f"2026-12-{n:02d}T09:00:00Z"} for n in range(1, 6)]}).encode(), ctype="application/json"),
    "/npm/one": answer(body=b'{"name": "one", "version": "1.2.0", "license": "MIT"}', ctype="application/json"),
    "/npm/two": answer(body=b'{"name": "two", "version": "2.0.0", "license": "MIT"}', ctype="application/json"),
    "/npm-date": answer(body=b'{"objects": []}', ctype="application/json"),
    "/api/status": answer(body=b"Connected as: 1\n2 slots available now.\n", ctype="text/plain"),
}


class ByPath(dict):
    def get(self, target, default=None):
        return super().get(target.partition("?")[0], answer(404, b"nothing"))


@pytest.fixture(scope="module")
def raw():
    with RawSite() as site:
        site.answers = ByPath(PAGES)
        site.answers["/map1.xml"] = answer(ctype="application/xml", body="<urlset>{}</urlset>".format("".join(
            f"<url><loc>{site.base}/a{n}</loc></url>" for n in ("", 1, 2))).encode())
        site.answers["/map2.xml"] = answer(ctype="application/xml", body="<urlset>{}</urlset>".format("".join(
            f"<url><loc>{site.base}/b{n}</loc></url>" for n in ("", 1, 2))).encode())
        site.answers["/api/interpreter"] = answer(ctype="application/json", body=json.dumps({"elements": [
            {"type": "node", "id": n, "lat": 54.3, "lon": 18.6, "tags": {"amenity": "cafe", "name": f"Cafe {n}", **more}}
            for n, more in enumerate(({"website": site.base + "/firm/"}, {}, {"website": site.base + "/firm2/"}), 1)]}).encode())
        yield site


@pytest.fixture(autouse=True)
def _apis(raw, monkeypatch):
    monkeypatch.setattr(RunContext, "crawler", functools.partialmethod(RunContext.crawler, min_interval=0))
    monkeypatch.setattr(JobPostings, "GREENHOUSE", raw.base + "/gh?board={}&content={}")
    monkeypatch.setattr(PackageInfo, "NPM", raw.base + "/npm/{}")
    monkeypatch.setattr(PackageInfo, "NPM_DATE", raw.base + "/npm-date?text={}")
    monkeypatch.setattr(render, "PipeBrowser", FakeBrowser)
    monkeypatch.setattr(render, "find_browser", lambda: "a browser")


START, CRAWL = {"startUrls": ["/"]}, {"startUrls": ["/"], "maxPages": 12, "maxDepth": 4}
RUNS = {
    "website-content-crawler four at once": dict(CRAWL, maxConcurrency=4),
    "website-content-crawler in a browser": dict(CRAWL, render=True, maxPages=5),
    "screenshot": {"startUrls": ["/", "/a"], "pdf": True, "waitMillis": 0},
    "website-content-crawler": CRAWL, "link-checker": CRAWL, "seo-audit": CRAWL, "structured-data": CRAWL,
    "product-catalog": CRAWL, "articles": CRAWL, "events": CRAWL,
    "change-monitor": dict(CRAWL, monitorName="mine"), "usage-rights": START,
    "extract": dict(CRAWL, examples=[{"url": "/a", "fields": {"name": "A"}}, {"url": "/b", "fields": {"name": "B"}}]),
    "read-page": {"startUrls": ["/", "/a", "/b"]},
    "sitemap": START, "security-headers": {"startUrls": ["/", "/a", "/b"]}, "robots-audit": START,
    "llms-txt": START, "feed-reader": {"startUrls": ["/", "/feed2.xml"]},
    "contact-details": {"startUrls": ["/firm/", "/firm2/"]},
    "job-postings": {"boards": ["/", "greenhouse:acme", "/b"], "watchName": "mine", "maxPagesPerSite": 4},
    "package-info": {"packages": ["npm:one", "npm:two", "npm:gone"]},
    "lead-list": {"category": "cafe", "city": "Town", "onlyWithWebsite": False, "endpoint": "/api/interpreter"},
    "pipeline": {"steps": [{"actor": "sitemap", "input": {"startUrls": ["/"]}},
                           {"actor": "read-page", "input": {}, "urlsFrom": "url"}]},
    "pipeline with a crawl at its end": {"steps": [{"actor": "events", "input": CRAWL}]},
}


def whole(value, base):
    """The addresses of an input, which are written as paths above."""
    if isinstance(value, str):
        return base + value if value.startswith("/") else value
    if isinstance(value, dict):
        return {k: whole(v, base) for k, v in value.items()}
    return [whole(v, base) for v in value] if isinstance(value, list) else value


class Gone(BaseException):
    """The process is no more: nothing it still does reaches the disk."""


class Disk:
    """Writes until the process is gone, or asks the run to stop with that write."""

    def __init__(self, monkeypatch):
        self.writes, self.end, self.stop = 0, None, None
        for name in ("append_lines", "atomic_write"):
            monkeypatch.setattr(storage_module, name, self.counted(getattr(storage_module, name)))

    def counted(self, write):
        def writes(path, data):
            if self.end is not None and self.writes >= self.end:
                raise Gone
            write(path, data)
            self.writes += 1
            if self.stop is not None and self.writes == self.stop[0]:
                self.stop[1].set()
        return writes


def found(storage, run_id) -> tuple:
    """(items as a multiset, OUTPUT, failures, what it says at its end) of a run, without what differs between two runs."""
    def steady(value):
        text = re.sub(r"\d{14}-[0-9a-f]{8}", "RUN", json.dumps(value, sort_keys=True))
        return re.sub(r'"crawledAt": "[^"]*"', "", text)
    kv = storage.kv(run_id)
    return (collections.Counter(map(steady, storage.dataset(run_id).items())), steady(kv.get("OUTPUT")),
            steady(kv.get("FAILED_REQUESTS")), storage.load_run(run_id)["statusMessage"])


def differences(got, wanted) -> str:
    """In short, what a resumed run has otherwise than one that was not stopped."""
    lost, extra = wanted[0] - got[0], got[0] - wanted[0]
    first = next(iter([*extra, *lost]), "")[:300]
    return "; ".join(filter(None, (
        f"{sum(lost.values())} lost, {sum(extra.values())} too many, such as {first}" if first else "",
        f"OUTPUT {got[1]} and not {wanted[1]}" if got[1] != wanted[1] else "",
        f"failures {got[2]} and not {wanted[2]}" if got[2] != wanted[2] else "",
        f"{got[3]!r} and not {wanted[3]!r}" if got[3] != wanted[3] else "")))


def start(actor, raw, storage) -> dict:
    return prepare_run(actor.split()[0], whole(RUNS[actor], raw.base), storage)


def go(rec, storage, disk, end=None) -> bool:
    """Let a run go on for that many writes. True when it came to its end."""
    disk.writes, disk.end = 0, end
    try:
        rec = execute_run(rec, storage, allow_loopback=True)
    except Gone:
        return False
    finally:
        disk.end = None
    assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
    return True


@pytest.mark.parametrize("writes", (0, 1))
def test_a_record_is_there_as_it_was_or_as_it_was_to_be(tmp_path, monkeypatch, writes):
    """A list of what a watch has seen once came back as bytes: the process had ended before its type was written."""
    disk, kv = Disk(monkeypatch), Storage(tmp_path).kv("watch-mine")
    for before, now in ((None, ["a"]), (["a"], ["a", "b"])):
        disk.writes, disk.end = 0, writes
        with pytest.raises(Gone):
            kv.set("SEEN", now)
        assert kv.get("SEEN") == before
        disk.end = None
        kv.set("SEEN", now)
        assert kv.get("SEEN") == now


@pytest.mark.parametrize("actor", RUNS)
def test_a_run_that_is_killed_and_resumed_loses_nothing_and_repeats_nothing(tmp_path, raw, monkeypatch, actor):
    disk = Disk(monkeypatch)
    storage = Storage(tmp_path / "whole")
    rec = start(actor, raw, storage)
    assert go(rec, storage, disk)
    wanted, writes = found(storage, rec["id"]), disk.writes
    assert len(wanted[0]) == sum(wanted[0].values()) > 0
    step = 1 if EVERY_WRITE else max(1, writes // 8)
    for n in range(1, writes, step):
        storage = Storage(tmp_path / str(n))
        rec = start(actor, raw, storage)
        assert not go(rec, storage, disk, n)
        rec = run_actor(rec["actId"], None, storage, run_id=rec["id"], allow_loopback=True)
        assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
        assert not differences(found(storage, rec["id"]), wanted), f"killed after {n} of {writes} writes"
        assert rec["itemCount"] == sum(wanted[0].values())


@pytest.mark.parametrize("actor", RUNS)
def test_a_run_that_is_killed_again_and_again_gets_there(tmp_path, raw, monkeypatch, actor):
    disk = Disk(monkeypatch)
    storage = Storage(tmp_path / "whole")
    rec = start(actor, raw, storage)
    assert go(rec, storage, disk)
    wanted = found(storage, rec["id"])
    storage = Storage(tmp_path / "in parts")
    rec, parts = start(actor, raw, storage), 1
    while not go(rec, storage, disk, 2 + parts):
        rec, parts = prepare_run(rec["actId"], None, storage, run_id=rec["id"]), parts + 1
        assert parts < 60
    assert parts > 1 and not differences(found(storage, rec["id"]), wanted)


@pytest.mark.parametrize("actor", RUNS)
def test_a_run_that_is_asked_to_stop_and_resumed_loses_nothing_and_repeats_nothing(tmp_path, raw, monkeypatch, actor):
    """Such a run stores what it knows before it ends. An event that only a calendar had mentioned was there twice after
    the run had gone on to the page of the event."""
    disk = Disk(monkeypatch)
    storage = Storage(tmp_path / "whole")
    rec = start(actor, raw, storage)
    assert go(rec, storage, disk)
    wanted, writes, ended = found(storage, rec["id"]), disk.writes, collections.Counter()
    for n in range(1, writes, 1 if EVERY_WRITE else max(1, writes // 8)):
        storage = Storage(tmp_path / str(n))
        rec = start(actor, raw, storage)
        disk.writes, disk.stop = 0, (n, threading.Event())
        rec = execute_run(rec, storage, allow_loopback=True, abort_event=disk.stop[1])
        disk.stop = None
        ended[rec["status"]] += 1
        if rec["status"] == "ABORTED":          # and what it had stored for now is taken back when it goes on, or not yet
            go(prepare_run(rec["actId"], None, storage, run_id=rec["id"]), storage, disk, 1 + n % 5)
        rec = run_actor(rec["actId"], None, storage, run_id=rec["id"], allow_loopback=True)
        assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
        assert not differences(found(storage, rec["id"]), wanted), f"stopped with write {n} of {writes}"
        assert rec["itemCount"] == rec["stats"]["items"] == sum(wanted[0].values())
    assert ended["ABORTED"]
