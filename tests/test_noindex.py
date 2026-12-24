"""A page that says noindex: what it says is not stored, by whichever actor, and where it leads to is still followed."""
import json
import pathlib

import pytest
from fake_browser import shows
from raw_site import RawSite, answer

from ww_scraper import render
from ww_scraper.actor import Actor, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.archive import replay
from ww_scraper.storage import Storage

READERS = {"read-page", "seo-audit", "link-checker", "usage-rights"}     # each named in COMPLIANCE.md, with its reason
THINGS = [{"@type": "Product", "name": "{}", "offers": {"@type": "Offer", "price": "5", "priceCurrency": "PLN"}},
          {"@type": "Article", "headline": "{}"},
          {"@type": "Event", "name": "{}", "startDate": "2099-01-01"},
          {"@type": "JobPosting", "title": "{}", "hiringOrganization": {"name": "{}"}},
          {"@type": "Organization", "name": "{}", "telephone": "+48 600 100 200"}]
META = '<meta name="robots" content="noindex">'


def page(word, *links, head="") -> str:
    data = json.dumps({"@context": "https://schema.org", "@graph": THINGS}).replace("{}", word)
    return (f'<title>{word}</title>{head}<script type="application/ld+json">{data}</script><main><h1>{word}</h1>'
            f"<p>{word} {'words of this page ' * 20}</p>" + "".join(f'<a href="{u}">on</a>' for u in links) + "</main>")


def ok(text, **headers) -> bytes:
    return answer(200, text.encode(), **headers)


def site(mark="meta", links=("/beyond",), **pages):
    """/ leads to /marked, and only that one to /beyond."""
    marked = page("SECRET", *links, head=META if mark == "meta" else mark if mark.startswith("<") else "")
    more = {"X_Robots_Tag": mark.partition(" ")[2]} if mark.startswith("header ") else {}
    return RawSite({"/": ok(page("Start", "/marked")), "/marked": ok(marked, **more),
                    "/beyond": ok(page("Beyond")), None: answer(404, b""), **pages})


def stored(storage, rec) -> str:
    """Everything a run has written about pages, but for the list of what was left out."""
    folder = storage.root / "key_value_stores" / rec["id"]
    files = [p for p in folder.rglob("*") if p.is_file() and not p.name.startswith("EXCLUDED")]
    files += [p for p in (storage.root / "datasets").rglob("*") if p.is_file()]
    return "\n".join(p.read_text("utf-8", "replace") for p in files)


def crawl(raw, storage, actor, **data):
    field = "boards" if actor == "job-postings" else "startUrls"
    data = {field: [raw.base + "/"], "minIntervalSecs": 0, **data}
    if actor == "extract":
        data["examples"] = [{"url": raw.base + "/", "fields": {"title": "Start"}},
                            {"url": raw.base + "/beyond", "fields": {"title": "Beyond"}}]
    if actor == "contact-details":
        data["pagePatterns"] = ["*"]
    if actor == "llms-txt":
        data["mode"] = "generate"
    known = ACTORS[actor].input_schema["properties"]
    if "maxDepth" in known:
        data["maxDepth"] = 3
    return run_actor(actor, {k: v for k, v in data.items() if k in known}, storage, allow_loopback=True)


# What crawls pages: the rest asks an API, reads feeds, sitemaps, headers or robots.txt, or starts other actors.
CRAWLERS = sorted(name for name, actor in ACTORS.items() if ".crawl(" in pathlib.Path(
    __import__(type(actor).__module__, fromlist=["x"]).__file__).read_text("utf-8"))


def test_these_actors_crawl_and_the_exceptions_are_written_down():
    assert {name for name, actor in ACTORS.items() if actor.reads_noindex} == READERS < set(CRAWLERS)
    assert len(CRAWLERS) >= 14
    text = (pathlib.Path(__file__).parents[1] / "COMPLIANCE.md").read_text("utf-8")
    part = text.partition("### 3.")[2].partition("### 4.")[0]
    assert [name for name in READERS if f"`{name}`" not in part] == []


@pytest.mark.parametrize("mark", ["meta", "header noindex", "header none", "header ww-scraper: noindex"])
@pytest.mark.parametrize("actor", sorted(set(CRAWLERS) - READERS - {"screenshot"}))
def test_what_a_marked_page_says_is_not_stored(storage, actor, mark):
    with site(mark) as raw:
        rec = crawl(raw, storage, actor)
        assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
        assert "/marked" in raw.pages() and "SECRET" not in stored(storage, rec)
        deep = actor not in ("contact-details",) and "none" not in mark
        assert ("/beyond" in raw.pages()) is deep or actor == "extract"
        left = storage.kv(rec["id"]).get("EXCLUDED")
    assert [(entry["url"], entry["reason"]) for entry in left] == [
        (raw.base + "/marked", "noindex: the page asks to be left out")]
    assert rec["stats"]["noindex"] == 1 and storage.kv(rec["id"]).get("FAILED_REQUESTS") is None


def test_a_run_that_found_marked_pages_only_says_so(storage):
    with RawSite({"/": ok(page("SECRET", head=META)), None: answer(404, b"")}) as raw:
        rec = crawl(raw, storage, "website-content-crawler")
    assert rec["statusMessage"] == "nothing stored: 1 left out, marked noindex (see EXCLUDED)"


@pytest.mark.parametrize("before, after", [(META, ""), ("", META)])
def test_the_mark_counts_before_and_after_the_scripts_of_a_page(storage, monkeypatch, before, after):
    """A script may add the mark, and one that takes it away does not undo it: search engines do not even run it."""
    monkeypatch.setattr(render, "render_page", shows(page("SECRET", "/beyond", head=after)))
    with RawSite({"/": ok(page("SECRET", head=before)), "/beyond": ok(page("Beyond")),
                  None: answer(404, b"")}) as raw:
        rec = crawl(raw, storage, "website-content-crawler", render=True, maxPages=1)
    assert rec["itemCount"] == 0 and rec["stats"]["noindex"] == 1 and "SECRET" not in stored(storage, rec)


def test_no_picture_is_kept_of_a_marked_page(storage, monkeypatch):
    monkeypatch.setattr(render, "render_page", shows(page("SECRET", head=META), screenshot=b"png", pdf=b"pdf"))
    with site() as raw:
        rec = crawl(raw, storage, "screenshot", startUrls=[raw.base + "/marked"], pdf=True, maxDepth=0)
    assert rec["itemCount"] == 0 and storage.kv(rec["id"]).get("OUTPUT")["failed"] == 0
    assert [key for key in storage.kv(rec["id"]).keys() if key.startswith(("screenshot", "page"))] == []


def test_a_page_that_gets_the_mark_leaves_the_snapshot_of_a_monitor(storage):
    plain, marked = ok(page("Text", head="")), ok(page("SECRET", head=META))
    with RawSite({"/": ok(page("Start", "/a")), "/a": plain, None: answer(404, b"")}) as raw:
        def look():
            return [(item["url"].removeprefix(raw.base), item["change"])
                    for item in storage.dataset(crawl(raw, storage, "change-monitor")["id"]).iter_items()]
        assert look() == [("/", "new"), ("/a", "new")]
        raw.answers["/a"] = marked
        assert look() == []
        raw.answers["/a"] = plain
        assert look() == [("/a", "new")]
        raw.answers["/"], raw.answers["/a"] = ok(page("Start")), marked       # asked for directly now
        assert look() == [("/", "changed")]
        assert "SECRET" not in json.dumps(storage.kv("monitor-default").get("SNAPSHOT"))


@pytest.mark.parametrize("mark, beyond", [("meta", True), ('<meta name="robots" content="noindex, nofollow">', False),
                                          ("header noindex", True), ("header noindex, nofollow", False)])
@pytest.mark.parametrize("actor", ["website-content-crawler", "link-checker", "seo-audit"])
def test_a_replay_finds_the_pages_behind_a_marked_one(storage, actor, mark, beyond):
    with site(mark) as raw:
        rec = run_actor(actor, {"startUrls": [raw.base + "/"], "minIntervalSecs": 0, "maxDepth": 3}, storage,
                        allow_loopback=True, options={"archive": True})
        assert ("/beyond" in raw.pages()) is beyond
    archive = b"".join(p.read_bytes() for p in (storage.root / "archives" / rec["id"]).glob("*.jsonl"))
    assert b"SECRET" not in archive
    out = replay(storage, rec["id"])
    assert out["notArchived"] == out["onlyBefore"] == out["onlyAfter"] == 0 and out["noindexPages"] == 1
    assert [x["url"] for x in out["changed"]] == ([raw.base + "/marked"] if actor == "seo-audit" else [])


def test_the_links_of_a_page_a_purpose_rules_out_are_in_the_archive(storage):
    with site('<meta name="tdm-reservation" content="1">') as raw:
        rec = run_actor("website-content-crawler", {"startUrls": [raw.base + "/"], "minIntervalSecs": 0, "maxDepth": 3},
                        storage, allow_loopback=True, options={"archive": True, "purpose": "tdm"})
        assert "/beyond" in raw.pages() and "SECRET" not in stored(storage, rec)
    out = replay(storage, rec["id"])
    assert out["notArchived"] == out["onlyBefore"] == out["onlyAfter"] == 0 and out["same"] == rec["itemCount"] == 2


@pytest.mark.parametrize("reads", [False, True])
def test_an_actor_of_your_own_gets_no_marked_page_unless_it_says_that_it_reads_them(tmp_path, monkeypatch, reads):
    class Own(Actor):
        name = "own"
        reads_noindex = reads
        input_schema = {"type": "object", "properties": {"startUrls": {"type": "array"}}}

        def run(self, ctx):
            def on_page(res, req, doc):
                ctx.push_data({"title": doc.title if doc else None, "excluded": res.excluded, "text": res.text()})
            ctx.crawler(min_interval=0).crawl(ctx.input["startUrls"], on_page)
    monkeypatch.setitem(ACTORS, "own", Own())
    storage = Storage(tmp_path / "s")
    with site() as raw:
        rec = run_actor("own", {"startUrls": [raw.base + "/marked"]}, storage, allow_loopback=True)
    first = next(storage.dataset(rec["id"]).iter_items())
    assert (first["title"], first["excluded"], "SECRET" in first["text"]) == (
        ("SECRET", False, True) if reads else (None, True, False))
