"""Bugs of runs and of the data they give, each one fixed: a test for what a user would have lost."""
import collections
import contextlib
import functools
import gzip
import json
import sys
import threading
import time
from urllib.parse import unquote

import pytest

from raw_site import RawSite, answer
from ww_scraper import tasks
from ww_scraper.actor import Actor, RunContext, execute_run, prepare_run, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.actors.package_info import PackageInfo
from ww_scraper.launcher import Launcher
from ww_scraper.storage import RequestQueue, Storage

QUIET = {"minIntervalSecs": 0}


class Answers(dict):
    """The query of a call to the map is another one each time."""

    def get(self, target, default=None):
        if target and target.startswith("/api/"):
            target = target.partition("?")[0]
        return super().get(target, default)


@pytest.fixture
def serve():
    """serve(pages) starts a local site; pages: target -> str (HTML), bytes (a whole answer) or a function."""
    sites = []

    def start(pages=None):
        site = RawSite().__enter__()
        sites.append(site)
        site.answers = Answers(site.answers)
        site.answers[None] = answer(404, b"nothing")
        for target, what in (pages or {}).items():
            site.answers[target] = answer(body=what.encode()) if isinstance(what, str) else what
        return site

    yield start
    for site in sites:
        site.__exit__()


def html(title, text="", links=(), head="") -> str:
    anchors = "".join(f'<p><a href="{u}">{u}</a></p>' for u in links)
    return (f"<html><head><title>{title}</title>{head}</head><body><main><h1>{title}</h1>"
            f"<p>{text or 'Text of ' + title}</p>{anchors}</main></body></html>")


def ld(*things) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps(t)}</script>' for t in things)


def job(title, **more) -> dict:
    return {"@type": "JobPosting", "title": title, "datePosted": "2026-12-01", "hiringOrganization": {"name": "Firm"}, **more}


def product(n) -> dict:
    return {"@type": "Product", "name": f"Product {n}", "sku": f"S{n}", "offers": {"price": "5", "priceCurrency": "PLN"}}


def xml(body, ctype="application/xml") -> bytes:
    return answer(body=body if isinstance(body, bytes) else body.encode(), ctype=ctype)


def urlset(*urls) -> str:
    return "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


def run(storage, actor, data=None, **kw) -> dict:
    if data is not None and "minIntervalSecs" in ACTORS[actor].input_schema.get("properties", {}):
        data = dict(QUIET, **data)
    return run_actor(actor, data, storage, allow_loopback=True, **kw)


def resume(storage, rec, **kw) -> dict:
    return run_actor(rec["actId"], None, storage, run_id=rec["id"], allow_loopback=True, **kw)


def items(storage, rec) -> list:
    return storage.dataset(rec["defaultDatasetId"]).items()


def stop_after(monkeypatch, pushes) -> threading.Event:
    """An event that asks the run to stop once the actor has stored that many times."""
    stop, seen, push = threading.Event(), [], RunContext.push_data

    def pushed(self, data):
        stored = push(self, data)
        seen.append(stored)
        if len(seen) == pushes:
            stop.set()
        return stored

    monkeypatch.setattr(RunContext, "push_data", pushed)
    return stop


def stopping(site, stop, body) -> None:
    """A page that asks the run to stop while it is being served."""
    def serve_it(_, conn):
        stop.set()
        conn.sendall(body)
    return serve_it


def overpass(site, *places) -> str:
    """Make the site answer as the map does, with these places; returns the endpoint."""
    site.answers["/api/status"] = xml("Connected as: 1\n2 slots available now.\n", "text/plain")
    elements = [{"type": "node", "id": n, "lat": 54.3, "lon": 18.6, "tags": tags} for n, tags in enumerate(places, 1)]
    site.answers["/api/interpreter"] = xml(json.dumps({"elements": elements}), "application/json")
    return site.base + "/api/interpreter"


def at_once(work, *values) -> None:
    threads = [threading.Thread(target=work, args=(v,)) for v in values]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


# --- sitemap -----------------------------------------------------------------------------

def test_a_sitemap_with_pictures_gives_the_addresses_of_the_pages(serve, storage):
    """A shop owner got the addresses of product photos in place of the product pages."""
    site = serve()
    image = "<image:image><image:loc>{}/uploads/{}.jpg</image:loc></image:image>"
    site.answers["/sitemap.xml"] = xml(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">'
        f"<url><loc>{site.base}/lamp</loc>{image.format(site.base, 'lamp')}</url>"
        f"<url><loc>{site.base}/chair</loc>{image.format(site.base, 'a')}{image.format(site.base, 'b')}</url></urlset>")
    rec = run(storage, "sitemap", {"startUrls": [site.base]})
    assert [i["url"] for i in items(storage, rec)] == [site.base + "/lamp", site.base + "/chair"]


def test_a_damaged_compressed_sitemap_does_not_cost_the_other_sites(serve, storage):
    """One broken .gz file failed the whole run, and the healthy sites after it gave nothing."""
    bad, good = serve(), serve()
    packed = bytearray(gzip.compress(urlset(*(f"{bad.base}/p{i}" for i in range(500))).encode()))
    packed[200:220] = b"\xff" * 20
    bad.answers["/sitemap.xml"] = xml(bytes(packed), "application/gzip")
    good.answers["/sitemap.xml"] = xml(urlset(good.base + "/x"))
    rec = run(storage, "sitemap", {"startUrls": [bad.base, good.base]})
    assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
    assert good.base + "/x" in [i["url"] for i in items(storage, rec)]


FOUR = urlset(*(f"https://x.example/g{i}" for i in range(4))).encode()
MANY = gzip.compress(urlset(*(f"https://x.example/p{i}" for i in range(40))).encode())


@pytest.mark.parametrize("body, ctype, wanted", [
    (gzip.compress(FOUR[:60]) + gzip.compress(FOUR[60:]), "application/gzip", [f"https://x.example/g{i}" for i in range(4)]),
    *((f'<?xml version="1.0" encoding="{e}"?>{urlset("https://x.example/żółw")}'.encode(e), "application/xml",
       ["https://x.example/żółw"]) for e in ("utf-16", "iso-8859-2")),
], ids=["gzip in two members", "utf-16", "iso-8859-2"])
def test_an_unusual_sitemap_is_read_whole(serve, storage, body, ctype, wanted):
    """Addresses were silently missing or garbled."""
    site = serve({"/sitemap.xml": xml(body, ctype)})
    rec = run(storage, "sitemap", {"startUrls": [site.base]})
    assert [unquote(i["url"]) for i in items(storage, rec)] == wanted


def test_a_compressed_sitemap_that_breaks_off_is_reported(serve, storage):
    """Half of the list was missing and nothing said so."""
    site = serve({"/sitemap.xml": xml(MANY[:-60], "application/gzip")})
    rec = run(storage, "sitemap", {"startUrls": [site.base]})
    assert len(items(storage, rec)) < 40
    assert storage.kv(rec["id"]).get("FAILED_REQUESTS")


class Gone(BaseException):
    """The process is killed."""


def test_a_run_killed_as_it_ticks_off_a_page_still_reads_what_the_page_links_to(serve, storage, monkeypatch):
    """A crash at the wrong moment lost every page behind the one just done."""
    site = serve({"/": html("Start", links=["/a", "/b"]), "/a": html("A"), "/b": html("B")})
    mark = RequestQueue.mark_handled

    def killed(self, *args, **kwargs):
        mark(self, *args, **kwargs)
        monkeypatch.setattr(RequestQueue, "mark_handled", mark)
        raise Gone

    monkeypatch.setattr(RequestQueue, "mark_handled", killed)
    rec = prepare_run("website-content-crawler", dict(QUIET, startUrls=[site.base + "/"]), storage)
    with contextlib.suppress(Gone):
        execute_run(rec, storage, allow_loopback=True)
    rec = resume(storage, rec)
    assert sorted(i["title"] for i in items(storage, rec)) == ["A", "B", "Start"]


@pytest.mark.parametrize("actor", ["sitemap", "contact-details", "security-headers", "llms-txt", "feed-reader", "robots-audit"])
def test_a_resumed_run_does_not_store_the_first_addresses_again(serve, storage, monkeypatch, actor):
    """A list made in two parts held the same records twice."""
    sites = []
    for n in range(4):
        site = serve({"/": html(f"Site {n}", "mail: biuro@firm.example"),
                      "/llms.txt": xml("# Firm\n\n## Docs\n\n- [a](/a)\n", "text/plain")})
        site.answers["/sitemap.xml"] = xml(urlset(site.base + "/a"))
        site.answers["/f.xml"] = xml(f"<rss><channel><title>{n}</title><item><title>E{n}</title></item></channel></rss>")
        sites.append(site)
    start = [s.base + ("/f.xml" if actor == "feed-reader" else "/") for s in sites]
    stop = stop_after(monkeypatch, 2)
    rec = run(storage, actor, {"startUrls": start}, abort_event=stop)
    assert rec["status"] == "ABORTED"
    stop.clear()
    rec = resume(storage, rec)
    seen = collections.Counter(json.dumps(i, sort_keys=True) for i in items(storage, rec))
    assert rec["status"] == "SUCCEEDED" and len(seen) == 4 and set(seen.values()) == {1}, sorted(seen.values())


@pytest.mark.parametrize("at", [3, 6])
def test_a_resumed_crawl_keeps_the_host_that_the_start_address_redirected_to(serve, storage, monkeypatch, at):
    """example.com that leads to www.example.com lost pages after a resume."""
    site = serve({"/": html("Start", links=[f"/p{i}" for i in range(6)])})
    for i in range(6):
        site.answers[f"/p{i}"] = answer(body=html(f"P{i}", links=[f"/q{i}"]).encode())
        site.answers[f"/q{i}"] = answer(body=html(f"Q{i}").encode())
    door = serve({"/": answer(301, b"", Location=site.base + "/")})
    stop = stop_after(monkeypatch, at)
    rec = run(storage, "website-content-crawler", {"startUrls": [door.base + "/"], "maxDepth": 3}, abort_event=stop)
    assert rec["status"] == "ABORTED"
    stop.clear()
    rec = resume(storage, rec)
    assert len(items(storage, rec)) == 13, rec["statusMessage"]


def test_a_named_dataset_is_not_given_the_same_records_again(serve, storage, monkeypatch):
    """A dataset that collects over many runs got the first part of a resumed run twice."""
    site = serve({f"/p{i}": html(f"P{i}") for i in range(6)})
    stop = stop_after(monkeypatch, 3)
    data = {"startUrls": [f"{site.base}/p{i}" for i in range(6)], "maxDepth": 0}
    rec = run(storage, "website-content-crawler", data, abort_event=stop, options={"datasetName": "pages"})
    stop.clear()
    rec = resume(storage, rec)
    urls = [i["url"] for i in storage.dataset("pages").items()]
    assert len(urls) == len(set(urls)) == 6


def test_max_items_counts_the_records_from_before_a_resume(serve, storage, monkeypatch):
    """A limit of 10 gave 17 records after a resume."""
    site = serve({f"/p{i}": html(f"P{i}") for i in range(20)})
    stop = stop_after(monkeypatch, 7)
    data = {"startUrls": [f"{site.base}/p{i}" for i in range(20)], "maxDepth": 0}
    rec = run(storage, "website-content-crawler", data, abort_event=stop, options={"maxItems": 10})
    assert len(items(storage, rec)) == 7
    stop.clear()
    rec = resume(storage, rec)
    assert len(items(storage, rec)) == 10


@pytest.mark.parametrize("at", [None, 6])
def test_max_pages_does_not_count_the_addresses_that_lead_to_a_page_already_read(serve, storage, monkeypatch, at):
    """A limit of 12 pages gave 6 to 10 when links were redirects to pages already read."""
    pages = {"/": html("Start", links=[x for i in range(6) for x in (f"/a{i}/", f"/a{i}")] + [f"/m{i}" for i in range(10)])}
    for i in range(6):
        pages[f"/a{i}"] = answer(301, b"", Location=f"/a{i}/")
        pages[f"/a{i}/"] = html(f"A{i}")
    pages.update({f"/m{i}": html(f"M{i}") for i in range(10)})
    site = serve(pages)
    stop = stop_after(monkeypatch, at or 1000)
    rec = run(storage, "website-content-crawler", {"startUrls": [site.base + "/"], "maxPages": 12}, abort_event=stop)
    if at:
        stop.clear()
        rec = resume(storage, rec)
    assert len(items(storage, rec)) == 12


@pytest.mark.parametrize("status", [500, 404])
def test_a_resume_does_not_forget_the_pages_that_failed_before_it(serve, storage, monkeypatch, status):
    """A run with failed pages ended as a clean success, without the records and without the list of failures."""
    monkeypatch.setattr(RunContext, "crawler", functools.partialmethod(RunContext.crawler, max_retries=0))
    pages = {"/": html("Start", links=["/f0", "/f1", "/g0", "/g1"]), "/g0": html("G0"), "/g1": html("G1")}
    pages.update({f"/f{i}": answer(status, b"no") for i in range(2)})
    site = serve(pages)
    stop = threading.Event()
    site.answers["/g0"] = stopping(site, stop, answer(body=html("G0").encode()))
    rec = run(storage, "website-content-crawler", {"startUrls": [site.base + "/"]}, abort_event=stop)
    assert rec["status"] == "ABORTED" and rec["stats"]["failed"] == 2
    stop.clear()
    if status == 500:                               # the server is well again
        site.answers.update({f"/f{i}": answer(body=html(f"F{i}").encode()) for i in range(2)})
    rec = resume(storage, rec)
    if status == 500:
        assert len(items(storage, rec)) == 5, rec["statusMessage"]
    else:
        assert rec["stats"].get("failed") == 2 and len(storage.kv(rec["id"]).get("FAILED_REQUESTS") or []) == 2


def stopped_pipeline(serve, storage) -> dict:
    """A pipeline that was stopped while its only step was at the second page."""
    site = serve({f"/p{i}": html(f"P{i}") for i in range(3)})
    stop = threading.Event()
    site.answers["/p1"] = stopping(site, stop, answer(body=html("P1").encode()))
    step = {"actor": "read-page", "input": dict(QUIET, startUrls=[f"{site.base}/p{i}" for i in range(3)])}
    return run(storage, "pipeline", {"steps": [step]}, abort_event=stop)


def test_the_runs_of_a_pipeline_stay_linked_after_a_resume(serve, storage):
    """The record of a resumed run forgot which runs belonged to it."""
    rec = stopped_pipeline(serve, storage)
    assert set(rec["childRunIds"]) <= set(resume(storage, rec).get("childRunIds") or ())


def test_a_child_run_that_is_resumed_alone_still_names_its_parent(serve, storage):
    """A step of a pipeline that was resumed by itself no longer said whose step it was."""
    rec = stopped_pipeline(serve, storage)
    child = storage.load_run(rec["childRunIds"][0])
    assert child["status"] == "ABORTED"
    assert resume(storage, child).get("parentRunId") == rec["id"]


def test_a_resumed_lead_list_goes_on_with_the_runs_it_had_started(serve, storage):
    """A resume asked the map and read the websites a second time, in new runs."""
    site = serve()
    stop = threading.Event()
    endpoint = overpass(site, *({"amenity": "cafe", "name": f"Cafe {n}", "website": f"{site.base}/c{n}"} for n in (1, 2)))
    site.answers["/c1"] = stopping(site, stop, answer(body=html("C1").encode()))
    site.answers["/c2"] = answer(body=html("C2").encode())
    data = {"category": "cafe", "city": "Town", "endpoint": endpoint, "maxPagesPerSite": 1}
    rec = run(storage, "lead-list", data, abort_event=stop)
    assert rec["status"] == "ABORTED"
    stop.clear()
    rec = resume(storage, rec)
    assert rec["status"] == "SUCCEEDED" and len(items(storage, rec)) == 2, rec["statusMessage"]
    assert sum(t.startswith("/api/interpreter") for t in site.asked) == 1
    assert collections.Counter(r["actId"] for r in storage.list_runs()) == {"lead-list": 1, "places": 1, "contact-details": 1}


def test_a_run_cannot_be_resumed_twice_at_once(storage):
    """Two resumes of one run were both taken and stored everything double."""
    stop = threading.Event()
    stop.set()
    rec = run(storage, "read-page", {"startUrls": ["http://127.0.0.1:1/"]}, abort_event=stop)
    assert rec["status"] == "ABORTED"
    prepare_run("read-page", None, storage, run_id=rec["id"])
    with pytest.raises(Exception, match="still running"):
        prepare_run("read-page", None, storage, run_id=rec["id"])


def test_a_canonical_learned_on_the_blog_does_not_drop_the_pages_of_the_shop(serve, storage):
    """A shop gave 4 of its 20 products because its blog names one canonical for all its pages."""
    pages = {"/": html("Start", links=[f"/blog?page={i}" for i in range(1, 5)] + [f"/shop?page={i}" for i in range(1, 6)])}
    for i in range(1, 5):
        pages[f"/blog?page={i}"] = html(f"Blog {i}", head="<link rel='canonical' href='/blog'>")
    for i in range(1, 6):
        pages[f"/shop?page={i}"] = html(f"Shop {i}", links=[f"/item-{i}{j}" for j in range(4)])
        for j in range(4):
            pages[f"/item-{i}{j}"] = html(f"Item {i}{j}", head=ld(product(f"{i}{j}")))
    rec = run(storage, "product-catalog", {"startUrls": [serve(pages).base + "/"], "maxDepth": 3, "maxPages": 100})
    assert len(items(storage, rec)) == 20


@pytest.mark.parametrize("address, canonical", [("/list?page={}", "/list"), ("/product?id={}", "/product")])
def test_a_canonical_without_the_number_does_not_drop_pages_that_differ(serve, storage, address, canonical):
    """A common template mistake cost a shop most of its pages."""
    head = f"<link rel='canonical' href='{canonical}'>"
    pages = {"/": html("Start", links=[address.format(i) for i in range(1, 7)])}
    for i in range(1, 7):
        words = " ".join(f"word{i}x{n}" for n in range(60))
        pages[address.format(i)] = html(f"Lamp {i}", words, links=[f"/only-from-{i}"], head=head)
        pages[f"/only-from-{i}"] = html(f"Behind {i}")
    rec = run(storage, "website-content-crawler", {"startUrls": [serve(pages).base + "/"], "maxDepth": 3})
    assert len(items(storage, rec)) == 13


@pytest.mark.parametrize("budget, limit, workers", [("maxRequests", 8, 4), ("maxRequests", 8, 8), ("maxBytes", 3000, 8)])
def test_every_page_that_a_budget_paid_for_is_stored(serve, storage, budget, limit, workers):
    """With several workers pages were fetched, then thrown away, and the budget was overrun."""
    def slow(body):
        def send(_, conn):
            time.sleep(0.05)
            conn.sendall(answer(body=body.encode()))
        return send

    pages = {"/": html("Start", links=[f"/p{i}" for i in range(30)])}
    pages.update({f"/p{i}": slow(html(f"P{i}", "x " * 100)) for i in range(30)})
    site = serve(pages)
    data = {"startUrls": [site.base + "/"], "maxConcurrency": workers}
    rec = run(storage, "website-content-crawler", data, options={budget: limit})
    fetched = len(site.pages())
    assert len(items(storage, rec)) == fetched
    if budget == "maxRequests":
        assert fetched == limit - 1 and rec["stats"]["requests"] == limit          # robots.txt is one of them


def test_the_timeout_still_holds_when_a_budget_is_used_up(serve, storage):
    """A run with a time limit of one second went on for as long as the slowest page took."""
    def hanging(_, conn):
        time.sleep(4)
        conn.sendall(answer(body=html("Slow").encode()))

    pages = {f"/p{i}": html(f"P{i}") for i in range(5)}
    site = serve({"/": html("Start", links=["/slow", *pages]), "/slow": hanging, **pages})
    began = time.monotonic()
    rec = run(storage, "website-content-crawler", {"startUrls": [site.base + "/"], "maxConcurrency": 4},
              options={"timeoutSecs": 1, "maxRequests": 4})
    assert rec["status"] == "TIMED-OUT", f"{rec['status']} after {time.monotonic() - began:.1f} s"


@pytest.mark.parametrize("given", [{"maxItems": 2}, None])
def test_a_limit_given_at_the_start_of_a_task_counts(serve, storage, given):
    """A task with its own limit ignored the smaller one asked for at the start."""
    site = serve({f"/p{i}": html(f"P{i}") for i in range(5)})
    data = dict(QUIET, startUrls=[f"{site.base}/p{i}" for i in range(5)], maxDepth=0)
    if given:
        tasks.save_task(storage, "pages", "website-content-crawler", data, {"maxItems": 4})
        rec = tasks.run_task(storage, "pages", given, allow_loopback=True)
    else:       # an empty option must not wipe out the limit of the input
        rec = run(storage, "website-content-crawler", dict(data, maxItems=2), options={"maxItems": None})
    assert rec["itemCount"] == 2


def test_new_jobs_that_max_items_left_out_come_in_the_next_run(serve, storage):
    """A watch remembered postings as reported that it had never stored."""
    jobs = [job(f"Job {i}", identifier=f"J{i}") for i in range(6)]
    site = serve({"/": html("Work", head=ld(*jobs))})
    data = {"boards": [site.base + "/"], "watchName": "mine"}
    got = []
    for _ in range(3):
        rec = run(storage, "job-postings", data, options={"maxItems": 2})
        got += [i["title"] for i in items(storage, rec)]
    assert sorted(got) == [f"Job {i}" for i in range(6)]


def test_changes_that_max_items_left_out_come_in_the_next_run(serve, storage):
    """A monitor forgot changed pages that it had not reported."""
    site = serve({"/": html("Start", links=[f"/p{i}" for i in range(4)])})

    def version(word):
        site.answers.update({f"/p{i}": answer(body=html(f"P{i}", f"{word} text {i}").encode()) for i in range(4)})

    data = {"startUrls": [site.base + "/"], "monitorName": "shop"}
    version("old")
    run(storage, "change-monitor", data)
    version("new")
    got = []
    for _ in range(2):
        rec = run(storage, "change-monitor", data, options={"maxItems": 2})
        got += [i["url"][-3:] for i in items(storage, rec)]
    assert sorted(got) == [f"/p{i}" for i in range(4)]


def test_two_runs_with_one_watch_name_at_once_both_keep_their_memory(serve, storage):
    """The run that ended last wiped out what the other had seen, so old jobs came back as new."""
    gate = threading.Barrier(2)

    def board(name):
        def send(_, conn):
            with contextlib.suppress(threading.BrokenBarrierError):
                gate.wait(timeout=3)
            conn.sendall(answer(body=html("Work", head=ld(job(f"Job {name}", identifier=name))).encode()))
        return send

    site = serve({"/k": board("k"), "/l": board("l")})

    def watch(name):
        data = {"boards": [f"{site.base}/{name}"], "watchName": "both", "maxPagesPerSite": 1}
        return items(storage, run(storage, "job-postings", data))

    at_once(watch, *"kl")
    gate.abort()
    assert [i["title"] for n in "kl" for i in watch(n)] == []


def test_update_of_a_record_keeps_the_changes_of_two_threads(storage):
    """Of two changes made to one record at the same time, one was lost."""
    def add(name):
        for n in range(25):
            storage.kv("shared").update("SEEN", lambda old: time.sleep(0.001) or [*(old or ()), f"{name}{n}"])

    at_once(add, *"ab")
    assert len(set(storage.kv("shared").get("SEEN"))) == 50


def test_every_job_board_has_its_own_page_limit(serve, storage):
    """The first board used up maxPagesPerSite and the second was never read."""
    boards = []
    for x in "AB":
        pages = {"/": html(f"Work {x}", links=[f"/o{i}" for i in range(3)])}
        pages.update({f"/o{i}": html(f"O{i}", head=ld(job(f"{x}{i}", identifier=f"{x}{i}"))) for i in range(3)})
        boards.append(serve(pages).base + "/")
    rec = run(storage, "job-postings", {"boards": boards, "maxPagesPerSite": 4})
    assert sorted(i["title"] for i in items(storage, rec)) == ["A0", "A1", "A2", "B0", "B1", "B2"]


def test_jobs_that_share_one_identifier_are_all_kept(serve, storage):
    """A firm that writes its own number as the identifier got one posting of six."""
    ident = {"@type": "PropertyValue", "name": "Firm", "value": "5840001234"}
    pages = {"/": html("Work", links=[f"/o{i}" for i in range(6)])}
    pages.update({f"/o{i}": html(f"O{i}", head=ld(job(f"Job {i}", identifier=ident, url=f"/o{i}"))) for i in range(6)})
    rec = run(storage, "job-postings", {"boards": [serve(pages).base + "/"]})
    assert sorted(i["title"] for i in items(storage, rec)) == [f"Job {i}" for i in range(6)]


def steps_over(site, pages, actor, data=(), **more) -> dict:
    """A pipeline that reads the sitemap of the site, which lists these paths, and then every page of it."""
    site.answers["/sitemap.xml"] = xml(urlset(*(site.base + p for p in pages)))
    return {"steps": [{"actor": "sitemap", "input": dict(QUIET, startUrls=[site.base])},
                      dict({"actor": actor, "input": dict(QUIET, **dict(data)), "urlsFrom": "url"}, **more)]}


def test_max_items_of_a_pipeline_is_not_cut_from_the_steps_in_between(serve, storage):
    """With maxItems=5 the list of addresses was cut to 5, and no product came out of them."""
    pages = {f"/o{i}": html(f"About {i}") for i in range(5)}
    pages.update({f"/p{i}": html(f"P{i}", head=ld(product(i))) for i in range(5)})
    rec = run(storage, "pipeline", steps_over(serve(pages), pages, "product-catalog", {"maxDepth": 0}), options={"maxItems": 5})
    assert rec["itemCount"] == 5, rec["statusMessage"]


@pytest.mark.parametrize("more, stored", [({"maxUrls": 150}, 150), ({}, 100)], ids=["maxUrls=150", "no maxUrls"])
def test_a_pipeline_hands_on_as_many_addresses_as_asked_or_says_what_it_left_out(serve, storage, more, stored):
    """Only 100 of 150 addresses went on, and the run did not say so."""
    pages = {f"/p{i}": html(f"P{i}") for i in range(150)}
    rec = run(storage, "pipeline", steps_over(serve(pages), pages, "read-page", **more))
    assert rec["itemCount"] == stored, rec["statusMessage"]
    if stored < 150:
        assert "50" in rec["statusMessage"]


def test_a_misspelled_urls_from_is_an_error(serve, storage):
    """A typo gave a successful run with nothing in it."""
    pages = {"/p": html("P")}
    spec = steps_over(serve(pages), pages, "read-page")
    spec["steps"][1]["urlsFrom"] = "adress"
    rec = run(storage, "pipeline", spec)
    assert rec["status"] == "FAILED" and "adress" in rec["statusMessage"]


def test_one_broken_website_address_does_not_cost_the_list_of_leads(serve, storage):
    """A single bad address on the map made the run fail with no lead at all."""
    endpoint = overpass(serve(), {"shop": "bakery", "name": "Bakery", "website": "http://www.bad address/"})
    rec = run(storage, "lead-list", {"tags": ["shop=bakery"], "city": "Town", "endpoint": endpoint})
    assert rec["status"] == "SUCCEEDED" and [i["name"] for i in items(storage, rec)] == ["Bakery"], rec["statusMessage"]


# --- feeds, links, packages ---------------------------------------------------------------

@pytest.mark.parametrize("encoding", ["iso-8859-2", "windows-1250"])
def test_a_feed_keeps_its_polish_letters(serve, storage, encoding):
    """Titles in a Central European encoding came out as question marks."""
    feed = (f'<?xml version="1.0" encoding="{encoding}"?><rss><channel><title>Łódź</title>'
            "<item><title>Żółta gęś</title></item></channel></rss>")
    site = serve({"/f.xml": xml(feed.encode(encoding), f"application/rss+xml; charset={encoding}")})
    rec = run(storage, "feed-reader", {"startUrls": [site.base + "/f.xml"]})
    assert [(i["feedTitle"], i["title"]) for i in items(storage, rec)] == [("Łódź", "Żółta gęś")]


RSS = "<rss><channel><title>F</title><item><title>W{}</title></item></channel></rss>"
ALTERNATE = "<link rel='alternate' type='application/rss+xml' href='/k{}.xml'>"


def feeds(serve):
    pages = {"/": html("Start", head="".join(ALTERNATE.format(i) for i in range(4))), "/none": html("None")}
    pages.update({f"/k{i}.xml": xml(RSS.format(i), "application/rss+xml") for i in range(4)})
    return serve(pages)


def test_a_feed_given_and_also_named_by_a_page_is_stored_once(serve, storage):
    """Every entry of such a feed was in the dataset twice."""
    site = feeds(serve)
    rec = run(storage, "feed-reader", {"startUrls": [site.base + "/", site.base + "/k0.xml"]})
    assert sorted(i["title"] for i in items(storage, rec)) == ["W0", "W1", "W2", "W3"]


def test_feeds_left_out_by_max_feeds_are_mentioned(serve, storage):
    """Half of the feeds were skipped without a word."""
    rec = run(storage, "feed-reader", {"startUrls": [feeds(serve).base + "/"], "maxFeeds": 2})
    assert "2" in rec["statusMessage"] and "feed" in rec["statusMessage"]


def test_a_page_without_feeds_is_reported(serve, storage):
    """An empty success did not tell whether there was no feed or nothing in it."""
    rec = run(storage, "feed-reader", {"startUrls": [feeds(serve).base + "/none"]})
    assert rec["statusMessage"] or storage.kv(rec["id"]).get("FAILED_REQUESTS")


def test_links_left_out_by_max_links_are_mentioned(serve, storage):
    """A report on 3 of 7 links read as a report on the whole site."""
    site = serve({"/": html("Start", links=[f"/gone{i}" for i in range(6)])})
    rec = run(storage, "link-checker", {"startUrls": [site.base + "/"], "maxLinks": 3})
    assert "4" in rec["statusMessage"] and "maxLinks" in rec["statusMessage"]


@pytest.mark.parametrize("page", [
    answer(body=html("Start", links=["/x"], head="<meta name='robots' content='nofollow'>").encode()),
    answer(body=html("Start", links=["/x"]).encode(), X_Robots_Tag="nofollow"),
], ids=["meta", "header"])
def test_the_link_checker_does_not_follow_the_links_of_a_nofollow_page(serve, storage, page):
    """A site that says nofollow had its links asked for all the same."""
    site = serve({"/": page, "/x": html("X")})
    run(storage, "link-checker", {"startUrls": [site.base + "/"]})
    assert "/x" not in site.asked


def test_the_newest_packagist_version_is_the_highest_one(serve, storage, monkeypatch):
    """A security release of an old line was reported as the latest version."""
    versions = {v: {"version": v, "time": f"2026-12-0{n}T10:00:00+00:00"}
                for n, v in enumerate(("v7.4.2", "v6.4.31", "v5.4.50"), 1)}
    body = json.dumps({"package": {"name": "a/b", "versions": versions}})
    site = serve({"/a/b.json": xml(body, "application/json")})
    monkeypatch.setattr(PackageInfo, "PACKAGIST", site.base + "/{}.json")
    rec = run(storage, "package-info", {"packages": ["packagist:a/b"]})
    assert items(storage, rec)[0]["version"] == "v7.4.2"


@pytest.mark.parametrize("name", ["react", "JSONStream", "Base64"])
def test_an_npm_package_has_its_release_date_also_with_capitals_in_its_name(serve, storage, monkeypatch, name):
    """The promised date was always empty, and old packages with capitals were refused."""
    found = {"objects": [{"package": {"name": name, "version": "1.0.0", "date": "2026-11-05T10:00:00.000Z"}}]}
    site = serve({f"/{name}/latest": xml(json.dumps({"name": name, "version": "1.0.0"}), "application/json"),
                  f"/search?text={name}": xml(json.dumps(found), "application/json")})
    monkeypatch.setattr(PackageInfo, "NPM", site.base + "/{}/latest")
    monkeypatch.setattr(PackageInfo, "NPM_DATE", site.base + "/search?text={}", raising=False)
    rec = run(storage, "package-info", {"packages": [f"npm:{name}"]})
    assert [i["publishedAt"] for i in items(storage, rec)] == ["2026-11-05T10:00:00.000Z"]


# --- runs of any actor --------------------------------------------------------------------

def add_actor(monkeypatch, work, fields=None):
    class Own(Actor):
        name = title = description = "test-own"
        input_schema = {"type": "object", "properties": {}}
        dataset_schema = fields

        def run(self, ctx):
            work(ctx)

    monkeypatch.setitem(ACTORS, "test-own", Own())


def test_a_generator_of_items_is_stored_when_the_actor_has_a_schema(storage, monkeypatch):
    """The check of the items used the generator up, and nothing was stored."""
    add_actor(monkeypatch, lambda ctx: ctx.push_data({"n": i} for i in range(5)),
              {"fields": {"type": "object", "properties": {"n": {"type": "integer"}}}})
    rec = run(storage, "test-own", {})
    assert rec["status"] == "SUCCEEDED" and [i["n"] for i in items(storage, rec)] == list(range(5))


def test_a_set_in_the_state_comes_back_as_a_list(storage, monkeypatch):
    """A resumed actor got the text of its set in place of its members."""
    add_actor(monkeypatch, lambda ctx: ctx.use_state().update(seen={1, 2}))
    rec = run(storage, "test-own", {})
    assert sorted(storage.kv(rec["id"]).get("STATE")["seen"]) == [1, 2]


@pytest.mark.parametrize("work", [lambda ctx: ctx.use_state().update(x={("a", 1): 1}), lambda ctx: sys.exit(1)],
                         ids=["state JSON cannot hold", "sys.exit"])
def test_an_actor_that_goes_wrong_ends_its_run_as_failed(storage, monkeypatch, work):
    """The error came out of run_actor and took the program that called it down."""
    add_actor(monkeypatch, work)
    try:
        rec = run(storage, "test-own", {})
    except (Exception, SystemExit) as e:
        pytest.fail(f"run_actor raised {type(e).__name__}: {e}")
    assert rec["status"] == "FAILED" and rec["statusMessage"]


def test_a_run_aborted_while_it_waits_for_its_turn_sends_its_webhook(serve, storage, monkeypatch):
    """A program that waits for the webhook of a cancelled run waited for ever."""
    monkeypatch.setenv("WW_SCRAPER_WEBHOOK_HOSTS", "127.0.0.1")
    monkeypatch.setenv("WW_SCRAPER_WEBHOOK_SECRET", "only-for-this-test")
    release = threading.Event()

    def held(_, conn):
        release.wait(5)
        conn.sendall(answer(body=html("Held").encode()))

    site = serve({"/held": held, "/hook": answer(body=b"ok")})
    launcher = Launcher(storage, max_runs=1, allow_loopback=True)
    data = dict(QUIET, startUrls=[site.base + "/held"])
    first, second = prepare_run("read-page", data, storage), prepare_run("read-page", data, storage)
    launcher.launch(first)
    deadline = time.monotonic() + 5
    while "/held" not in site.asked and time.monotonic() < deadline:
        time.sleep(0.02)
    launcher.launch(second, webhooks=[{"requestUrl": site.base + "/hook"}])
    try:
        assert launcher.abort(second["id"])
        assert storage.load_run(second["id"])["status"] == "ABORTED"
        assert "/hook" in site.asked
    finally:
        release.set()
        launcher.stop(5)


# --- things that pages describe in schema.org data -------------------------------------------

def shop_item(name, sku=None, **more) -> dict:
    offer = {"@type": "Offer", "price": "10.00", "priceCurrency": "PLN", "availability": "InStock"}
    return {"@type": "Product", "name": name, **({"sku": sku} if sku else {}), "offers": offer, **more}


def in_a_list(*things) -> dict:
    return {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": n, "item": thing}
                                                     for n, thing in enumerate(things, 1)]}


@pytest.mark.parametrize("name, price, low, high", [
    ("list", None, 10.0, 20.0), ("alone", None, 10.0, 20.0), ("range", 10.0, 10.0, 20.0), ("small", 0.125, None, None),
    ("one price", 12.0, None, None)])
def test_prices_of_an_offer_in_any_shape(serve, storage, name, price, low, high):
    range_of = {"@type": "AggregateOffer", "lowPrice": "10.00", "highPrice": "20.00", "priceCurrency": "PLN"}
    offers = {"list": [range_of], "alone": range_of, "small": {"@type": "Offer", "price": "0,125", "priceCurrency": "PLN"},
              "range": [{"@type": "Offer", "price": p, "priceCurrency": "PLN"} for p in ("20.00", "10.00")],
              "one price": {"@type": "Offer", "priceSpecification": {"price": "12", "priceCurrency": "PLN"}}}[name]
    site = serve({"/": html("P", head=ld({"@type": "Product", "name": "P", "offers": offers}))})
    rec = run(storage, "product-catalog", {"startUrls": [site.base + "/"]})
    [item] = items(storage, rec)
    assert (item["price"], item["lowPrice"], item["highPrice"], item["currency"]) == (price, low, high, "PLN")


def test_two_shops_may_give_different_products_the_same_number(serve, storage):
    shops = [serve({"/": html("P", head=ld(shop_item(name, "1001")))}) for name in ("Lamp", "Bicycle")]
    rec = run(storage, "product-catalog", {"startUrls": [shop.base + "/" for shop in shops]})
    assert [item["name"] for item in items(storage, rec)] == ["Lamp", "Bicycle"]


def test_the_sizes_of_a_product_are_told_apart_although_all_carry_the_number_of_the_whole(serve, storage):
    sizes = [shop_item(f"Boot {size}", None, size=str(size)) for size in (40, 41, 42)]
    group = {"@type": "ProductGroup", "name": "Boot", "gtin13": "5901234123457", "productGroupID": "B", "hasVariant": sizes}
    site = serve({"/": html("Boot", head=ld(group))})
    rec = run(storage, "product-catalog", {"startUrls": [site.base + "/"]})
    assert [(item["name"], item["gtin"]) for item in items(storage, rec)] == [(f"Boot {n}", None) for n in (40, 41, 42)]


@pytest.mark.parametrize("data", [
    {"@graph": shop_item("P", "1")}, {"@type": "WebPage", "mainEntity": shop_item("P", "1")},
    {**shop_item("P", "1"), "@type": "https://schema.org/Product"}, in_a_list(shop_item("P", "1")),
    {"@type": "Car", "name": "P", "offers": {"price": 1}}], ids=["graph", "mainEntity", "address", "list", "car"])
def test_a_product_is_found_wherever_the_page_puts_it(serve, storage, data):
    rec = run(storage, "product-catalog", {"startUrls": [serve({"/": html("P", head=ld(data))}).base + "/"]})
    assert [item["name"] for item in items(storage, rec)] == ["P"]


@pytest.mark.parametrize("pages, only_in_lists", [(10, 0), (2, 1)])
def test_a_product_is_stored_as_its_own_page_describes_it(serve, storage, pages, only_in_lists):
    """The category page comes first and knows less: a dataset had the prices without the numbers and the brand."""
    site = serve()
    short = [{"@type": "Product", "name": name, "url": f"{site.base}/{name.lower()}", "offers": {"price": 5}}
             for name in ("Lamp", "Chair")]
    site.answers["/"] = answer(body=html("Shop", links=["/lamp", "/chair"], head=ld(in_a_list(*short))).encode())
    for name in ("Lamp", "Chair"):
        site.answers["/" + name.lower()] = answer(body=html(name, head=ld(shop_item(name, name[0], brand="Nord"))).encode())
    rec = run(storage, "product-catalog", {"startUrls": [site.base + "/"], "maxPages": pages})
    assert [(item["name"], item["brand"]) for item in items(storage, rec)] == [
        ("Lamp", "Nord"), ("Chair", None if only_in_lists else "Nord")]
    out = storage.kv(rec["id"]).get("OUTPUT")
    assert (out["products"], out["onlyInLists"], out["duplicates"]) == (2, only_in_lists, 2 - only_in_lists)


@pytest.fixture
def calendar(serve):
    """A site whose calendar says less about a meeting than the page of the meeting."""
    site = serve()
    host = {"@type": "Person", "name": "jan.kowalski@firm.example"}
    short = {"@type": "Event", "name": "Meeting", "startDate": "2099-01-15", "url": site.base + "/meeting", "organizer": host}
    site.answers["/"] = answer(body=html("Calendar", links=["/meeting"], head=ld(in_a_list(short))).encode())
    site.answers["/meeting"] = answer(body=html("Meeting", head=ld(
        {**short, "location": {"@type": "Place", "name": "Hall"}})).encode())
    return site


def stopped_after_a_page(monkeypatch, *args, **more) -> dict:
    """A run that is asked to stop when it has handled its first page."""
    stop, mark = threading.Event(), RequestQueue.mark_handled

    def marks(*args, **more):
        mark(*args, **more)
        stop.set()
    with monkeypatch.context() as m:
        m.setattr(RequestQueue, "mark_handled", marks)
        rec = run(*args, abort_event=stop, **more)
    assert rec["status"] == "ABORTED"
    return rec


def places_of(rows) -> list:
    return [row["location"]["name"] for row in rows]


def test_what_a_list_says_is_stored_at_a_stop_for_now_and_not_written_down_in_the_open(calendar, storage, monkeypatch):
    """The run ends after the list; resumed, it reads the page of the thing and stores it once."""
    rec = stopped_after_a_page(monkeypatch, storage, "events", {"startUrls": [calendar.base + "/"]})
    assert places_of(items(storage, rec)) == [None] and rec["itemCount"] == rec["itemsForNow"] == 1
    journal = "".join(p.read_text() for p in storage.root.rglob("*") if p.is_file() and "queue" in str(p))
    assert "Meeting" in journal and "jan.kowalski" not in journal
    rec = resume(storage, rec)
    assert places_of(items(storage, rec)) == ["Hall"] and "itemsForNow" not in rec
    assert storage.kv(rec["id"]).get("OUTPUT")["events"] == rec["stats"]["items"] == rec["itemCount"] == 1


def test_a_named_dataset_does_not_get_what_a_stopped_run_stored_for_now(calendar, storage, monkeypatch):
    rec = stopped_after_a_page(monkeypatch, storage, "events", {"startUrls": [calendar.base + "/"]},
                               options={"datasetName": "all"})
    assert storage.named_dataset("all").items() == [] and rec["itemCount"] == 1
    resume(storage, rec)
    assert places_of(storage.named_dataset("all").iter_items()) == ["Hall"]


def test_a_budget_ends_a_run_and_a_larger_one_lets_it_go_on_with_what_it_stored_for_now(calendar, storage):
    """robots.txt and the calendar are two requests."""
    data = {"startUrls": [calendar.base + "/"]}
    rec = run(storage, "events", data, options={"maxRequests": 2, "datasetName": "all"})
    assert (rec["status"], rec["itemsForNow"]) == ("SUCCEEDED", 1)
    assert places_of(storage.named_dataset("all").iter_items()) == places_of(items(storage, rec)) == [None]
    rec = run(storage, "events", None, run_id=rec["id"], options={"maxRequests": 9})
    assert places_of(items(storage, rec)) == ["Hall"]


def test_only_what_was_stored_for_now_is_taken_back(tmp_path):
    """The rest of a large dataset stays as it is, byte by byte."""
    storage = Storage(tmp_path)
    data = storage.dataset("d")
    data.push([{"n": n, "text": "ż" * 700} for n in range(2000)])
    kept, size = data.file.read_bytes(), data.size()
    assert size > 2 << 20
    data.go_back(size)
    data.push({"n": -1})
    data.go_back(size)
    assert data.file.read_bytes() == kept
    data.push({"n": 2000})
    assert [row["n"] for row in data.iter_items(1998)] == [1998, 1999, 2000]


def test_a_journal_counts_again_when_the_run_goes_on(tmp_path):
    def queue():
        return Storage(tmp_path).queue("q")
    first = queue()
    first.mark_done("a", kept={"stored": 5})
    first.begin_for_now(5)
    first.mark_done("b", kept={"stored": 9})
    first.begin_for_now(9)              # it holds from the first time on
    second = queue()
    assert (list(second.done), second.stored, second.for_now) == (["a"], 5, 5)
    second.go_on()
    second.mark_done("c")
    assert (list(queue().done), queue().for_now) == (["a", "c"], None)


def test_every_post_of_a_blog_is_stored_although_the_page_has_one_address(serve, storage):
    posts = [{"@type": "BlogPosting", "headline": f"Post {n}", "datePublished": f"2026-12-0{n}"} for n in range(1, 6)]
    site = serve()
    site.answers["/"] = answer(body=html(
        "Blog", head=ld(*posts) + f'<link rel="canonical" href="{site.base}/">').encode())
    rec = run(storage, "articles", {"startUrls": [site.base + "/"]})
    assert [item["headline"] for item in items(storage, rec)] == [f"Post {n}" for n in range(1, 6)]


def test_an_article_is_stored_once_under_all_its_addresses(serve, storage):
    site = serve()
    story = {"@type": "NewsArticle", "headline": "Storm", "datePublished": "2026-12-01"}
    page = html("Storm", links=["/amp/storm"], head=ld(story) + f'<link rel="canonical" href="{site.base}/storm">')
    site.answers["/storm"] = answer(body=page.encode())
    # the copy has another date, so only its address says that it is one
    copy = {**story, "datePublished": "2026-12-01T08:00:00Z"}
    site.answers["/amp/storm"] = answer(body=html("Storm", "Other words.", head=ld(copy)
                                                  + f'<link rel="canonical" href="{site.base}/storm">').encode())
    rec = run(storage, "articles", {"startUrls": [site.base + "/storm"]})
    assert [item["pageUrl"] for item in items(storage, rec)] == [site.base + "/storm"]


def test_articles_that_all_name_the_home_page_as_their_own_are_all_kept(serve, storage):
    site = serve()
    for n in range(3):
        story = {"@type": "Article", "headline": f"Story {n}", "url": site.base + "/", "mainEntityOfPage": site.base + "/"}
        site.answers[f"/s{n}"] = answer(body=html(f"Story {n}", f"Words {n}", [f"/s{n + 1}"] if n < 2 else [],
                                                  ld(story)).encode())
    rec = run(storage, "articles", {"startUrls": [site.base + "/s0"], "maxDepth": 5})
    assert [item["headline"] for item in items(storage, rec)] == ["Story 0", "Story 1", "Story 2"]


@pytest.mark.parametrize("date, older", [
    ("2026-12-24T10:00:00Z", False), (" 2026-12-24", False), ("12/24/2026", False), ("24.12.2026", False),
    ("Thu, 24 Dec 2026 10:00:00 GMT", False), ("December 24, 2026", False), ("some day", False), ("2026-12", False),
    ("2026-11-30", True), ("30.11.2026", True), ("Nov 30, 2026", True), ("2025", True)])
def test_an_article_is_too_old_only_when_its_date_says_so(serve, storage, date, older):
    site = serve({"/": html("A", head=ld({"@type": "Article", "headline": "A", "datePublished": date}))})
    rec = run(storage, "articles", {"startUrls": [site.base + "/"], "publishedAfter": "2026-12-01"})
    out = storage.kv(rec["id"]).get("OUTPUT")
    assert (rec["itemCount"], out["skippedOlder"], out["skippedUndated"]) == (0 if older else 1, int(older), 0)
    for item in items(storage, rec):
        odd = date.strip() not in ("2026-12-24T10:00:00Z", "2026-12-24", "2026-12")
        assert any("not an ISO 8601 date" in issue for issue in item["issues"]) == odd


def test_an_article_without_a_date_is_counted_when_a_date_was_asked_for(serve, storage):
    site = serve({"/": html("A", head=ld({"@type": "Article", "headline": "A"}))})
    rec = run(storage, "articles", {"startUrls": [site.base + "/"], "publishedAfter": "2026-12-01"})
    out = storage.kv(rec["id"]).get("OUTPUT")
    assert (rec["itemCount"], out["skippedOlder"], out["skippedUndated"]) == (0, 0, 1)


@pytest.mark.parametrize("kind", ["Event", "MusicEvent", "Festival", "Hackathon", "EventSeries", "CourseInstance"])
@pytest.mark.parametrize("start, past", [
    ("2099-01-15", False), (" 2099-01-15", False), ("01/15/2099", False), ("15.01.2099", False), ("soon", False),
    ("2020-01-15", True), ("15.01.2020", True), ("Jan 15, 2020", True)])
def test_an_event_is_past_only_when_its_date_says_so(serve, storage, kind, start, past):
    site = serve({"/": html("E", head=ld({"@type": kind, "name": "E", "startDate": start}))})
    rec = run(storage, "events", {"startUrls": [site.base + "/"]})
    assert (rec["itemCount"], storage.kv(rec["id"]).get("OUTPUT")["skippedPast"]) == (int(not past), int(past))
    assert [item["type"] for item in items(storage, rec)] == [kind] * (not past)


def test_a_page_with_hundreds_of_events_gives_all_of_them(serve, storage):
    """Only the first hundred objects of a page were read, and nothing said so."""
    found = [{"@type": "Event", "name": f"Event {n}", "startDate": "2099-01-15"} for n in range(250)]
    site = serve({"/": html("Calendar", head=ld(found))})
    assert run(storage, "events", {"startUrls": [site.base + "/"]})["itemCount"] == 250
    [item] = items(storage, run(storage, "structured-data", {"startUrls": [site.base + "/"]}))
    assert len(item["jsonLd"]) == 250


def test_the_days_of_a_festival_have_its_place(serve, storage):
    whole = {"@type": "Festival", "name": "Fest", "startDate": "2099-07-01", "location": {"@type": "Place", "name": "Port"},
             "subEvent": [{"@type": "Event", "name": f"Day {n}", "startDate": f"2099-07-0{n}"} for n in (1, 2)]}
    rec = run(storage, "events", {"startUrls": [serve({"/": html("Fest", head=ld(whole))}).base + "/"]})
    assert [(item["name"], item["location"]["name"]) for item in items(storage, rec)] == [
        ("Fest", "Port"), ("Day 1", "Port"), ("Day 2", "Port")]


def test_job_offers_in_a_list_are_read_and_those_with_a_page_come_from_it(serve, storage):
    site = serve()
    jobs = [job(f"Job {n}", url=f"{site.base}/job{n}") for n in (1, 2)]
    site.answers["/jobs"] = answer(body=html("Jobs", links=["/job1"], head=ld(in_a_list(*jobs))).encode())
    site.answers["/job1"] = answer(body=html("Job 1", head=ld(dict(jobs[0], employmentType="FULL_TIME"))).encode())
    rec = run(storage, "job-postings", {"boards": [site.base + "/jobs"]})
    assert sorted((item["title"], item["employmentType"]) for item in items(storage, rec)) == [
        ("Job 1", "FULL_TIME"), ("Job 2", None)]


def test_the_firms_of_a_list_are_not_the_contact_of_the_site(serve, storage):
    firms = in_a_list({"@type": "Organization", "name": "Another firm", "telephone": "+48 58 000 00 00"})
    own = {"@type": "Organization", "name": "This firm", "telephone": "+48 58 111 11 11"}
    site = serve({"/": html("Members", head=ld(firms, own))})
    [item] = items(storage, run(storage, "contact-details", {"startUrls": [site.base + "/"]}))
    assert "111" in json.dumps(item) and "Another firm" not in json.dumps(item) and "000 00 00" not in json.dumps(item)


# --- what was left out is said -----------------------------------------------------------------

def test_a_site_without_a_sitemap_is_named(serve, storage):
    """Five addresses of six sites, no failure and no word: which one had no sitemap?"""
    none, some = serve({"/": html("Start")}), serve({"/": html("Start")})
    some.answers["/sitemap.xml"] = xml(urlset("http://x.example/1"))
    data = {"startUrls": [none.base + "/", some.base + "/"]}
    rec = run(storage, "sitemap", data)
    assert rec["itemCount"] == 1 and rec["statusMessage"] == f"no sitemap: {none.base}" and rec["stats"]["failed"] == 0
    # /sitemap.xml is a guess; what robots.txt names should be there
    none.answers["/robots.txt"] = answer(body=f"Sitemap: {none.base}/map.xml".encode(), ctype="text/plain")
    rec = run(storage, "sitemap", data)
    [failure] = storage.kv(rec["id"]).get("FAILED_REQUESTS")
    assert failure["url"] == none.base + "/map.xml" and failure["reason"].startswith("HTTP 404")


def test_the_start_page_is_checked_before_its_links(serve, storage):
    """It was read, and still left out by maxLinks."""
    site = serve({"/": html("Start", links=[f"/gone{n}" for n in range(6)])})
    rec = run(storage, "link-checker", {"startUrls": [site.base + "/"], "maxLinks": 3})
    assert [i["url"].removeprefix(site.base) for i in items(storage, rec)] == ["/", "/gone0", "/gone1"]
    assert rec["statusMessage"] == "left out: 4 links beyond maxLinks=3"


def test_places_counts_what_was_stored(serve, storage):
    places = [{"type": "node", "id": n, "tags": {"name": f"Cafe {n}", "website": "https://a.test"}} for n in range(5)]
    found = answer(body=json.dumps({"elements": places}).encode(), ctype="application/json")
    site = serve({"/api/status": answer(), "/api/interpreter": found})
    data = {"category": "cafe", "city": "Gdańsk", "endpoint": site.base + "/api/interpreter"}
    rec = run(storage, "places", data, options={"maxItems": 2})
    out = storage.kv(rec["id"]).get("OUTPUT")
    assert rec["itemCount"] == out["results"] == out["withWebsite"] == 2 and out["leftOut"] == 3


# --- checks of a run -------------------------------------------------------------------------

def test_checks_of_a_pipeline_see_the_failures_of_its_steps(serve, storage):
    site = serve({"/s0": html("S0"), "/s1": html("S1")})
    site.answers["/sitemap.xml"] = xml(urlset(*(f"{site.base}/s{n}" for n in range(8))))
    steps = [{"actor": "sitemap", "input": dict(QUIET, startUrls=[site.base + "/"])},
             {"actor": "website-content-crawler", "input": dict(QUIET, maxDepth=0), "urlsFrom": "url"}]
    rec = run(storage, "pipeline", {"steps": steps}, options={"checks": {"maxFailed": 0, "maxFailedRatio": 0.5}})
    assert [(row["actual"], row["passed"]) for row in rec["checks"]["results"]] == [(6, False), (0.6667, False)]


@pytest.mark.parametrize("actor", ["feed-reader", "website-content-crawler", "structured-data"])
def test_the_share_of_failures_is_that_of_all_addresses(serve, storage, actor):
    """One feed of six was broken and a check for more than half of them raised an alarm."""
    site = serve({f"/{n}": html(f"Page {n}") for n in range(5)})
    if actor == "feed-reader":
        for n in range(5):
            link = f"<link>http://x.example/{n}</link>"
            site.answers[f"/{n}"] = xml(f"<rss><channel><title>F</title><item><title>W</title>{link}</item></channel></rss>",
                                        "application/rss+xml")
    urls = [f"{site.base}/{n}" for n in range(6)]
    rec = run(storage, actor, {"startUrls": urls, "maxDepth": 0} if actor != "feed-reader" else {"startUrls": urls},
              options={"checks": {"maxFailedRatio": 0.5}})
    assert rec["checks"] == {"passed": True, "results": [
        {"check": "maxFailedRatio", "expected": 0.5, "actual": 0.1667, "passed": True}]}
