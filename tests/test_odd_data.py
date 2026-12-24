"""What sites put into their data is not what schema.org describes: numbers as text, lists where one value
belongs, objects where a name belongs. The records keep the types their schema promises whatever comes, and
what nobody has foreseen costs one page and not the run."""
import json
import random
import re
from pathlib import Path

import pytest
from conftest import undeclared
from raw_site import RawSite, answer

from ww_scraper.actor import Actor, run_actor
from ww_scraper.actors import ACTORS, articles, contact_details, events, job_postings, package_info, places, product_catalog
from ww_scraper.crawler import PoliteCrawler
from ww_scraper.extract import Page
from ww_scraper.schema import check

URL = "https://shop.example/p/1"
VALUES = [None, True, False, 0, -1, 7, 3.5, 1e308, 10 ** 400, "", " ", "Oak lamp", "1.299,00 zl", "12", "true", "PLN",
          "\ud83d", "\x00", "https://shop.example/x?a=1", "//[", "http://[", "2026-13-45", "2026-12-24T10:00:00Z", "InStock",
          "a&amp;b", "x" * 3000]
COMMON = ("@type", "@id", "@value", "name", "value", "url", "price")


def words(module) -> list:
    """Every key an actor might ask for."""
    return sorted(set(re.findall(r'"([A-Za-z@][\w:]{1,30})"', Path(module.__file__).read_text(encoding="utf-8"))))


def odd(rnd, keys, depth=0):
    roll = rnd.random()
    if depth > 3 or roll < 0.55:
        return rnd.choice(VALUES)
    if roll < 0.75:
        return [odd(rnd, keys, depth + 1) for _ in range(rnd.randrange(4))]
    return {key: odd(rnd, keys, depth + 1) for key in rnd.sample(keys, min(len(keys), 6)) + rnd.sample(COMMON, 3)}


def thing(rnd, keys, *types) -> dict:
    """An object with about half of the keys, each with any value; its type is right, so that it is read."""
    out = {key: odd(rnd, keys) for key in keys if rnd.random() < 0.5}
    return dict(out, **{"@type": rnd.choice(types)}) if types else out


def page(*objects, **more) -> Page:
    return Page(url=URL, jsonld=list(objects), **more)


BUILDERS = {
    "product-catalog": (product_catalog, lambda rnd, keys: product_catalog.products_on_page(
        page(thing(rnd, keys, "Product", "ProductGroup"), {"@graph": [thing(rnd, keys, "Product"), thing(rnd, keys)]},
             microdata=[thing(rnd, keys, "Product")]), URL)),
    "articles": (articles, lambda rnd, keys: articles.articles_on_page(page(thing(rnd, keys, "Article", "NewsArticle")), URL)),
    "events": (events, lambda rnd, keys: [events.event(thing(rnd, keys, "Event", "MusicEvent"), URL)]),
    "job-postings": (job_postings, lambda rnd, keys: [
        job_postings.jobposting(thing(rnd, keys, "JobPosting"), URL), job_postings.greenhouse(thing(rnd, keys), "x"),
        job_postings.lever(thing(rnd, keys), "x"), job_postings.ashby(thing(rnd, keys), "x"),
        *(job_postings.ashby_board("window.__appData = " + json.dumps({"jobBoard": thing(rnd, keys)}), "x") or ())]),
    "package-info": (package_info, lambda rnd, keys: [
        read(thing(rnd, keys), "x", URL) for read in (package_info.npm, package_info.rubygems, package_info.packagist)]),
    "places": (places, lambda rnd, keys: [places.normalise(thing(rnd, keys))]),
}


@pytest.mark.parametrize("actor", BUILDERS)
def test_records_keep_their_types_whatever_a_page_says(actor):
    module, build = BUILDERS[actor]
    keys, fields, built = words(module), ACTORS[actor].dataset_schema["fields"], 0
    for seed in range(250):                         # 1500 were run when this was written
        for record in build(random.Random(seed), keys):
            assert check(fields, record) == [] and not undeclared(fields, record), seed
            json.dumps(record, allow_nan=False)
            built += 1
    assert built >= 250


def html(*objects, body="<h1>x</h1><p>text</p>") -> bytes:
    scripts = "".join(f"<script type='application/ld+json'>{json.dumps(o)}</script>" for o in objects)
    return answer(body=f"<title>A page</title>{scripts}<main>{body}</main>".encode())


def read(storage, site, actor, paths, **options):
    given = {"boards" if actor == "job-postings" else "startUrls": [site.base + p for p in paths], "minIntervalSecs": 0}
    if "maxDepth" in ACTORS[actor].input_schema["properties"]:
        given["maxDepth"] = 0
    rec = run_actor(actor, given, storage, allow_loopback=True, options=options)
    return rec, storage.dataset(rec["id"]).items()


@pytest.mark.parametrize("actor,module,types", [
    ("product-catalog", product_catalog, ("Product",)), ("articles", articles, ("Article",)), ("events", events, ("Event",)),
    ("job-postings", job_postings, ("JobPosting",)), ("contact-details", contact_details, ("Organization", "Store")),
    ("structured-data", contact_details, ("Thing",)), ("seo-audit", contact_details, ("Thing",)),
])
def test_a_run_reads_every_page_of_a_site_with_odd_data(storage, actor, module, types):
    keys = words(module)
    pages = {f"/{seed}": html(thing(random.Random(seed), keys, *types)) for seed in range(40)}
    with RawSite(pages) as site:
        rec, items = read(storage, site, actor, pages)
    assert rec["status"] == "SUCCEEDED" and items and not rec["stats"]["failed"], rec["statusMessage"]


def test_usual_deviations_are_read_and_not_lost(storage):
    """Seen on live sites: a tax number as a number, one value in a list, a value beside its language."""
    pages = {
        "/org": html({"@type": "Organization", "name": {"@value": "Shop"}, "taxID": 5271234567, "legalName": ["Shop Ltd", "Shop"],
                      "telephone": 48583001234, "address": [{"streetAddress": "Dluga 1", "postalCode": 80827}]}),
        "/product": html({"@type": "Product", "name": ["Lamp"], "sku": 1001.0, "mpn": 77, "size": 42, "offers": {
            "@type": "Offer", "price": ["10"], "priceCurrency": ["PLN"], "availability": ["https://schema.org/InStock"]}}),
        "/two": html({"@type": "Product", "name": "Rug", "offers": {"price": "10", "priceCurrency": ["PLN", "EUR"]}}),
        "/article": html({"@type": "Article", "headline": ["One", "Two"], "isAccessibleForFree": "False",
                          "datePublished": {"@type": "Date", "@value": "2026-01-01"}, "articleSection": {"name": "News"},
                          "inLanguage": ["pl", "en"]}),
        "/job": html({"@type": "JobPosting", "title": {"@value": "Baker", "@language": "en"}, "datePosted": ["2026-01-01"],
                      "identifier": {"value": 12}, "employmentType": ["FULL_TIME", "PART_TIME"], "jobLocation": {
                          "address": {"addressLocality": ["Gdansk"], "addressCountry": {"name": "PL"}}},
                      "baseSalary": {"currency": "PLN", "value": {"minValue": 30, "maxValue": 40.5, "unitText": "HOUR"}}}),
    }
    with RawSite(pages) as site:
        [org] = read(storage, site, "contact-details", ["/org"])[1]
        lamp, rug = read(storage, site, "product-catalog", ["/product", "/two"])[1]
        [article] = read(storage, site, "articles", ["/article"])[1]
        [job] = read(storage, site, "job-postings", ["/job"])[1]
    assert [org[k] for k in ("organization", "vatId", "legalName", "address")] == [
        "Shop", "5271234567", "Shop Ltd", "Dluga 1, 80827"]
    assert [p["number"] for p in org["phones"]] == ["48583001234"]
    assert [lamp[k] for k in ("name", "sku", "mpn", "size", "price", "currency", "availability")] == [
        "Lamp", "1001", "77", "42", 10.0, "PLN", "InStock"]
    # which of the two currencies it is would be a guess
    assert (rug["price"], rug["currency"]) == (10.0, None) and "price without currency" in rug["issues"]
    assert [article[k] for k in ("headline", "datePublished", "isAccessibleForFree", "section", "language")] == [
        "One", "2026-01-01", False, "News", "pl"]
    assert [job[k] for k in ("title", "postedAt", "id", "employmentType", "location", "salary")] == [
        "Baker", "2026-01-01", "12", "FULL_TIME, PART_TIME", "Gdansk, PL", "30-40.5 PLN HOUR"]


# --- what nobody has foreseen ------------------------------------------------------------------

class Fragile(Actor):
    """Trips over the pages it is told to, the way an actor does that met something new."""
    name = "test-fragile"
    input_schema = {"type": "object", "properties": {"startUrls": {"type": "array", "items": {"type": "string"}},
                                                     "maxConcurrency": {"type": "integer", "default": 1}}}
    trips, error = (), (KeyError, "price")

    def run(self, ctx):
        def on_page(res, req, doc):
            if req["url"].rsplit("/", 1)[-1] in self.trips:
                raise self.error[0](*self.error[1:])
            ctx.push_data({"url": req["url"], "ok": res.ok})
        ctx.crawler(min_interval=0).crawl(ctx.input["startUrls"], on_page, max_pages=20)


def crawl(storage, monkeypatch, paths, trips, error=(KeyError, "price"), resume=None, **inp):
    actor = Fragile()
    actor.trips, actor.error = trips, error
    monkeypatch.setitem(ACTORS, Fragile.name, actor)
    with RawSite({f"/{p}": answer(404, b"") for p in ("gone1", "gone2")}) as site:
        rec = run_actor(Fragile.name, dict(inp, startUrls=[f"{site.base}/{p}" for p in paths]), storage, allow_loopback=True)
        again = None
        if resume is not None:
            actor.trips = resume
            again = run_actor(Fragile.name, None, storage, allow_loopback=True, run_id=rec["id"])
    failed = storage.kv(rec["id"]).get("FAILED_REQUESTS") or []
    return (again or rec), [i["url"].rsplit("/", 1)[-1] for i in storage.dataset(rec["id"]).items()], failed


@pytest.mark.parametrize("workers", [1, 4])
@pytest.mark.parametrize("trips", [["a"], ["a", "b"], ["c"], ["b", "d", "e", "f"]])
def test_an_error_on_a_page_costs_this_page(storage, monkeypatch, workers, trips):
    rec, stored, failed = crawl(storage, monkeypatch, "abcdefg", trips, maxConcurrency=workers)
    assert rec["status"] == "SUCCEEDED" and stored == [p for p in "abcdefg" if p not in trips]
    assert [(f["url"][-1], f["reason"]) for f in failed] == [
        (p, "the actor could not handle this page: KeyError: 'price'") for p in trips]
    assert rec["statusMessage"] == f"{len(trips)} page(s) left out, the actor could not handle them (see FAILED_REQUESTS)"
    assert storage.log_path(rec["id"]).read_text().count("in on_page") == len(trips)             # where it happened
    assert storage.queue(rec["id"]).is_finished()


@pytest.mark.parametrize("paths,errors", [("a", 1), ("ab", 2), ("abcdefg", 3), (["gone1", "a", "gone2", "b"], 2)])
def test_an_actor_that_manages_no_page_is_broken(storage, monkeypatch, paths, errors):
    """Then the run says so, soon, and a resumed run reads the pages again."""
    rec, stored, _ = crawl(storage, monkeypatch, paths, "abcdefg")
    assert rec["status"] == "FAILED" and rec["statusMessage"].startswith("KeyError: 'price'")
    assert not set(stored) & set("abcdefg") and rec["stats"]["actorErrors"] == errors

    rec, stored, _ = crawl(storage, monkeypatch, paths, "abcdefg", resume=())
    assert rec["status"] == "SUCCEEDED" and sorted(stored) == sorted(paths)


def test_a_full_disk_ends_the_run_at_once(storage, monkeypatch):
    rec, stored, _ = crawl(storage, monkeypatch, "abc", ["b"], error=(OSError, 28, "No space left on device"))
    assert rec["status"] == "FAILED" and "No space left" in rec["statusMessage"] and stored == ["a"]


def test_without_a_run_the_error_reaches_the_caller():
    def on_page(res, req, doc):
        raise KeyError("price")
    with RawSite() as site, pytest.raises(KeyError):
        PoliteCrawler(min_interval=0, allow_loopback=True).crawl([site.base + "/"], on_page)
