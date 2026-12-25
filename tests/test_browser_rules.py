"""Pages that a crawl opens in a browser: its rules hold there too, whatever a page loads and wherever it leads
on to. Each test runs in the browser of fake_browser.py and, on a computer that has one, in Chrome."""
import threading

import pytest
from fake_browser import FakeBrowser
from raw_site import RawSite, answer

from ww_scraper import render
from ww_scraper.actor import run_actor
from ww_scraper.archive import replay
from ww_scraper.storage import Storage

needs_browser = pytest.mark.skipif(render.find_browser() is None, reason="no Chrome or Chromium installed")
WORDS = " ".join(f"word{i}" for i in range(60))
META = '<meta name="robots" content="noindex">'
STAYS = "render {}/: it leads on to {}, where the browser did not go: {}"


@pytest.fixture(params=["fake", pytest.param("chrome", marks=needs_browser)])
def browser(request, monkeypatch):
    if request.param == "fake":
        monkeypatch.setattr(render, "PipeBrowser", FakeBrowser)
        monkeypatch.setattr(render, "find_browser", lambda: "a browser")
    return request.param


def page(text, *more, head="", **headers) -> bytes:
    html = f"<html><head><title>{text}</title>{head}</head><body><main><p>{text} {WORDS}</p></main>{''.join(more)}</body></html>"
    return answer(200, html.encode(), **headers)


def script(*lines) -> str:
    return "<script>\n" + "\n".join(lines) + "\n</script>"


def go(to: str) -> str:
    return script(f'location.href = "{to}"')


def load(url: str) -> str:
    return f'fetch("{url}").then(r => r.text()).then(t => document.body.append(t))'


def redirect(to: str) -> bytes:
    return answer(302, b"", Location=to)


def for_browsers(what: bytes, others: bytes):
    """Two answers for one address."""
    def send(site, conn):
        conn.sendall(what if b"sec-fetch-dest" in site.said[-1][1].lower() else others)
    return send


def crawl(raw, storage, *starts, actor="website-content-crawler", options=None, allow_hosts=None, run_id=None, **inp):
    given = {"startUrls": [raw.base + s for s in starts or ("/",)], "minIntervalSecs": 0, "render": True, **inp}
    if actor == "website-content-crawler":
        given = {"maxDepth": 0, "wholePage": True, **given}         # what the scripts add stands beside the main content
    if actor == "screenshot":
        del given["render"]
    rec = run_actor(actor, None if run_id else given, storage, run_id=run_id, allow_loopback=True, options=options,
                    allow_hosts=allow_hosts)
    return rec, list(storage.dataset(rec["id"]).iter_items())


def texts(items) -> list:
    return [item["markdown"].split()[0] for item in items]


def second_site(raw) -> str:
    try:
        return raw.elsewhere()
    except OSError:
        pytest.skip("no IPv6 on this computer")


def log(storage, rec) -> str:
    return storage.log_path(rec["id"]).read_text("utf-8")


# --- where it goes ---------------------------------------------------------------------------------

FORBIDS = answer(200, b"User-agent: *\nDisallow: /private/\n", "text/plain")
WAYS = {"script": page("Front", go("/private/x")),
        "later": page("Front", script('setTimeout(() => {location.href = "/private/x"}, 1500)')),
        "meta": page("Front", head='<meta http-equiv="refresh" content="0;url=/private/x">'),
        "through another": page("Front", go("/step"))}


@pytest.mark.parametrize("way", WAYS)
def test_it_does_not_go_where_robots_txt_forbids(browser, storage, way):
    with RawSite({"/robots.txt": FORBIDS, "/": WAYS[way], "/step": redirect("/private/x"),
                  "/private/x": page("SECRET")}) as raw:
        rec, items = crawl(raw, storage)
    assert "/private/x" not in raw.asked and texts(items) == ["Front"] and items[0]["finalUrl"] == raw.base + "/"
    assert rec["stats"]["renderRefused"] == rec["stats"]["rendered"] == 1
    assert STAYS.format(raw.base, raw.base + "/private/x", "robots: disallowed by robots.txt") in log(storage, rec)


def test_a_redirect_that_only_the_browser_gets(browser, storage):
    with RawSite({"/robots.txt": FORBIDS, "/": for_browsers(redirect("/private/x"), page("Front")),
                  "/private/x": page("SECRET"), "/2": for_browsers(redirect("/3"), page("Front")), "/3": page("Third")}) as raw:
        rec, items = crawl(raw, storage, "/", "/2")
    assert "/private/x" not in raw.asked and rec["stats"]["renderFailed"] == 1
    assert [(texts([i])[0], i["finalUrl"]) for i in items] == [("Front", raw.base + "/"), ("Third", raw.base + "/3")]


@pytest.mark.parametrize("theirs, stays", [
    (answer(200, b"User-agent: *\nDisallow: /\n", "text/plain"), "robots: disallowed by robots.txt"),
    (answer(403, b""), "robots: robots.txt answered HTTP 403"),
    (answer(404, b""), "")])
def test_another_site_is_asked_for_its_robots_txt_first(browser, storage, theirs, stays):
    def robots(site, conn):
        conn.sendall(theirs if b"Host: [::1]" in site.said[-1][1] else answer(404, b""))
    with RawSite({"/robots.txt": robots}) as raw:
        there = second_site(raw) + "/there"
        raw.answers.update({"/": page("Front", go(there)), "/there": page("There")})
        rec, items = crawl(raw, storage)
        assert raw.asked.count("/robots.txt") == 2 and ("/there" in raw.asked) == (not stays)
        assert texts(items) == ["Front" if stays else "There"]
        assert not stays or STAYS.format(raw.base, there, stays) in log(storage, rec)


def test_hosts_that_are_not_allowed_get_nothing(browser, storage):
    with RawSite() as raw:
        there = second_site(raw)
        raw.answers["/"] = page("Front", f'<script src="{there}/s.js"></script>', script(load(there + "/d")), go(there + "/x"))
        rec, items = crawl(raw, storage, allow_hosts=["127.0.0.1"])
    assert not [said for _, said in raw.said if b"Host: [::1]" in said]
    assert texts(items) == ["Front"] and rec["stats"]["renderRefused"] == 3
    assert f"2 request(s) not made, host not allowed: {there}/" in log(storage, rec)


def test_it_does_not_go_to_private_addresses(browser, storage):
    with RawSite({"/": page("Front", go("http://169.254.169.254/latest/"))}) as raw:
        rec, items = crawl(raw, storage)
    assert texts(items) == ["Front"] and "where the browser did not go: ssrf: " in log(storage, rec)


def test_a_page_that_goes_on_and_on(browser, storage):
    with RawSite({"/": page("Front", go("/"))}) as raw:
        rec, items = crawl(raw, storage)
    assert texts(items) == ["Front"] and raw.asked.count("/") == 1 + render.MAX_PAGES
    assert items[0]["finalUrl"] == raw.base + "/" and rec["stats"].get("duplicates", 0) == 0


# --- the page it leads on to -----------------------------------------------------------------------

def test_a_page_that_leads_on_gives_the_page_it_leads_to(browser, storage):
    """As a redirect does: the other page is read, with its own headers, and counts once."""
    with RawSite({"/": page("Front", go("/next?b=2&a=1#part")), "/next?b=2&a=1": page("Next")}) as raw:
        rec, items = crawl(raw, storage, "/", "/next?b=2&a=1", maxDepth=1)
    assert [(texts([i])[0], i["url"], i["finalUrl"], i["status"]) for i in items] == [
        ("Next", raw.base + "/", raw.base + "/next?b=2&a=1", 200)]
    assert rec["stats"]["duplicates"] == 1


@pytest.mark.parametrize("front, following, stored", [
    ({}, {"X_Robots_Tag": "noindex"}, []), ({}, {"head": META}, []),
    ({"head": META}, {}, ["Next"]), ({"X_Robots_Tag": "noindex"}, {}, ["Next"])])
def test_noindex_is_about_the_page_that_says_it(browser, storage, front, following, stored):
    """Site builders mark the empty page that only leads on to the new address."""
    with RawSite({"/": page("Front", go("/next"), **front), "/next": page("Next", **following)}) as raw:
        rec, items = crawl(raw, storage)
    assert texts(items) == stored
    left = storage.kv(rec["id"]).get("EXCLUDED")
    assert left is None if stored else [entry["url"] for entry in left] == [raw.base + "/next"]


@pytest.mark.parametrize("other", [answer(404, b"gone"), answer(200, b"%PDF-", "application/pdf"), answer(204, b""),
                                   page("A file", Content_Disposition="attachment; filename=a.html")])
def test_what_is_no_page_leaves_the_page_that_leads_there(browser, storage, other):
    with RawSite({"/": page("Front", go("/other")), "/other": other}) as raw:
        rec, items = crawl(raw, storage)
    assert texts(items) == ["Front"] and "/other" in raw.asked and rec["stats"]["failed"] == 0


def test_a_picture_shows_the_page_it_leads_to(browser, storage):
    with RawSite({"/": page("Front", go("/next")), "/next": page("Next", '<img src="/a.png">'),
                  "/marked": page("Front", go("/secret")), "/secret": page("SECRET", head=META)}) as raw:
        rec, items = crawl(raw, storage, "/", "/marked", actor="screenshot", pdf=True, waitMillis=0)
        assert [i["finalUrl"] for i in items] == [raw.base + "/next"] and "/a.png" in raw.asked
        kept = [key for key in storage.kv(rec["id"]).keys() if key.startswith(("screenshot", "page"))]
        assert sorted(kept) == sorted([items[0]["screenshotKey"], items[0]["pdfKey"]])
        # nobody looks at the images when only the text is wanted
        raw.asked.clear()
        assert texts(crawl(raw, storage, "/next")[1]) == ["Next"] and "/a.png" not in raw.asked


# --- the budgets of a run ----------------------------------------------------------------------------

LOADS = page("Front", *(f'<script src="/s{i}.js"></script>' for i in range(5)), '<link rel="stylesheet" href="/s.css">',
             script(load("/data")))
PARTS = {**{f"/s{i}.js": answer(200, f'document.body.append("part{i} ")'.encode(), "text/javascript") for i in range(5)},
         "/s.css": answer(200, b"p {color: red}", "text/css"), "/data": answer(200, b"the-data", "text/plain")}


def test_all_that_a_page_loads_counts(browser, storage):
    with RawSite({"/": LOADS, **PARTS}) as raw:
        rec, (item,) = crawl(raw, storage)
        assert "part0 part1 part2 part3 part4" in item["markdown"] and "the-data" in item["markdown"]
        assert rec["stats"]["requests"] == len(raw.asked) == 2 + 1 + len(PARTS)       # robots.txt, the page, all of it again
        whole = len(raw.asked)

        raw.asked.clear()
        rec, items = crawl(raw, storage, options={"maxRequests": whole})             # the last request may use it up
        assert len(items) == 1 and len(raw.asked) == whole

        raw.asked.clear()
        rec, items = crawl(raw, storage, options={"maxRequests": 6})
        assert items == [] and len(raw.asked) <= rec["stats"]["requests"] == 6 and rec["status"] == "SUCCEEDED"
        assert rec["statusMessage"] == ("stopped at maxRequests=6 while a browser was loading a page: "
                                        "all that a page asks for counts")
        again, items = crawl(raw, storage, run_id=rec["id"], options={"maxRequests": 100})
        assert texts(items) == ["Front"] and again["statusMessage"] == ""


def test_the_bytes_of_a_page_count_as_they_come(browser, storage):
    big = answer(200, b" " * 3_000_000, "text/javascript")
    with RawSite({"/": page("Front", '<script src="/big.js"></script>'), "/big.js": big}) as raw:
        rec, items = crawl(raw, storage, options={"maxBytes": 1_000_000})
        assert items == [] and 1_000_000 <= rec["stats"]["bytes"] < 1_300_000
        assert rec["statusMessage"].startswith("stopped at maxBytes=1000000 while a browser was loading a page")
        assert len(crawl(raw, storage, options={"maxBytes": 10_000_000})[1]) == 1


def test_a_page_that_is_cut_does_not_take_the_others_with_it(browser, storage):
    """Three pages at a time, and the first one asks for so much that the budget ends in the middle of it."""
    ready = threading.Event()

    def slow(site, conn):
        ready.wait(20)
        conn.sendall(answer(200, "\n".join(load(f"/more{i}") for i in range(40)).encode(), "text/javascript"))

    def last(site, conn):
        conn.sendall(answer(200, b"", "text/javascript"))
        ready.set()
    with RawSite({"/": page("Greedy", '<script src="/slow.js"></script>'), "/slow.js": slow, "/b": page("B"),
                  "/c": page("C", '<script src="/last.js"></script>'), "/last.js": last,
                  None: answer(200, b"", "text/plain")}) as raw:
        rec, items = crawl(raw, storage, "/", "/b", "/c", maxConcurrency=3, options={"maxRequests": 20})
    assert texts(items) == ["B", "C"] and len(raw.asked) <= rec["stats"]["requests"] == 20
    assert "while a browser was loading" in rec["statusMessage"]


# --- politeness --------------------------------------------------------------------------------------

def test_every_page_waits_for_its_turn(browser, storage):
    """The crawler, the browser and the page it leads on to: three visits, with a pause between them."""
    with RawSite({"/": page("Front", go("/next")), "/next": page("Next")}) as raw:
        crawl(raw, storage, minIntervalSecs=0.4)
        times = [when for when, said in raw.said if b" / " in said or b" /next " in said]
    assert len(times) == 3 and min(b - a for a, b in zip(times, times[1:])) > 0.35


def test_a_pause_that_the_browser_is_asked_for_holds_for_the_crawl(browser, storage):
    with RawSite({"/": for_browsers(answer(429, b"", Retry_After="3600"), page("Front")), "/two": page("Two")}) as raw:
        rec, items = crawl(raw, storage, "/", "/two")
    assert texts(items) == ["Front"] and "/two" not in raw.asked and rec["stats"]["hostPaused"] == 1


# --- how long it waits ---------------------------------------------------------------------------------

def shell(*lines) -> bytes:
    return answer(200, f'<html><body><div id="root"></div>{script(*lines)}</body></html>'.encode())


@pytest.mark.parametrize("ms, counter", [(1000, None), (6000, "renderRetried"), (60_000, "renderEmpty")])
def test_a_page_built_by_scripts_gets_more_time_once(browser, storage, ms, counter):
    with RawSite({"/": shell(f'setTimeout(() => {{document.body.append("Built {WORDS}")}}, {ms})')}) as raw:
        rec, items = crawl(raw, storage)
    assert raw.asked.count("/") == 2                    # the crawler and the browser: it is not opened again
    assert {k: v for k, v in rec["stats"].items() if k in ("renderRetried", "renderEmpty") and v} == (
        {counter: 1} if counter else {})
    assert texts(items) == ["Built"] if counter != "renderEmpty" else "try waitForSelector" in log(storage, rec)


# --- archive and replay -----------------------------------------------------------------------------------

USAGE = '<meta name="tdm-reservation" content="1">'
KEPT = {
    "a page": ({"/": LOADS, **PARTS}, {}, ["Front"]),
    "it leads on": ({"/": page("Front", go("/next")), "/next": page("Next", go("/last")), "/last": page("Last")}, {}, ["Last"]),
    "it loads itself": ({"/": page("Front", go("/"))}, {}, ["Front"]),
    "marked, leads on": ({"/": page("Front", go("/next"), head=META), "/next": page("Next")}, {}, ["Next"]),
    "leads on to a marked one": ({"/": page("Front", go("/next")), "/next": page("SECRET", head=META)}, {}, []),
    "marked": ({"/": page("SECRET", head=META)}, {}, []),
    "marked by a script's page": ({"/": page("Front", go("/next")), "/next": page("SECRET", X_Robots_Tag="none")}, {}, []),
    "the other one is reserved": ({"/": page("Front", go("/next")), "/next": page("SECRET", head=USAGE)}, {"purpose": "tdm"}, []),
    "cut": ({"/": LOADS, **PARTS}, {"maxRequests": 6}, []),
    "the browser fails": ({"/": for_browsers(answer(500, b""), page("Front"))}, {}, ["Front"]),
}


@pytest.mark.parametrize("case", KEPT)
def test_a_replay_shows_what_the_browser_showed(browser, storage, case, monkeypatch):
    answers, options, stored = KEPT[case]
    with RawSite(answers) as raw:
        rec, items = crawl(raw, storage, options={"archive": True, **options})
        assert texts(items) == stored
        asked = len(raw.asked)
        monkeypatch.setattr(render, "render_page", lambda *a, **k: pytest.fail("a replay opens nothing"))
        out = replay(storage, rec["id"])
        assert len(raw.asked) == asked
    assert (out["same"], out["changed"], out["onlyBefore"], out["onlyAfter"], out["notArchived"]) == (len(stored), [], 0, 0, 0)
    side = Storage(out["storage"])
    again = side.load_run(out["replayId"])
    assert again["statusMessage"] == rec["statusMessage"]
    for name in ("requests", "bytes", "rendered", "renderFailed", "noindex", "usageExcluded"):
        assert again["stats"].get(name, 0) == rec["stats"].get(name, 0), name
    left = [[(entry["url"], entry["reason"]) for entry in where.kv(run["id"]).get("EXCLUDED") or ()]
            for where, run in ((storage, rec), (side, again))]
    assert left[0] == left[1]
    kept = b"".join(path.read_bytes() for path in (side.root).rglob("*") if path.is_file())
    assert b"SECRET" not in kept
