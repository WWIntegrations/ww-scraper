"""What a host asks for, and what a run may cost, holds for every request: pages, robots.txt, redirects, files."""
import gzip
import time
import zlib

import pytest
import requests

from raw_site import RawSite, answer
from ww_scraper import compliance
from ww_scraper.actor import run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.archive import replay
from ww_scraper.compliance import RobotsCache, host_list, make_session
from ww_scraper.crawler import PoliteCrawler, may_pass
from ww_scraper.storage import Storage

PAGE = b"<title>Page</title><main><h1>Page</h1><p>Some words that make a page.</p></main>"


def later(status, secs):
    return answer(status, b"", Retry_After=str(secs))


def crawl(storage, urls, actor="website-content-crawler", **options):
    return run_actor(actor, {"startUrls": urls, "minIntervalSecs": 0, "maxDepth": 0}, storage, allow_loopback=True,
                     options=options)


def failures(storage, rec):
    return {f["url"].rsplit("/", 1)[1]: f["reason"] for f in storage.kv(rec["id"]).get("FAILED_REQUESTS") or []}


@pytest.fixture(autouse=True)
def at_once(monkeypatch):
    monkeypatch.setattr(RobotsCache, "network_backoff", 0)


# --- pauses ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", [429, 503, 403])
def test_a_host_that_asks_for_an_hour_gets_it(storage, status):
    with RawSite({"/busy": later(status, 3600)}) as site:
        rec = crawl(storage, [f"{site.base}/{p}" for p in ("a", "busy", "b", "c")])
        assert site.pages() == ["/a", "/busy"]
        why = f"HTTP {status}: 127.0.0.1 asked for a pause of 3600 s"
        assert failures(storage, rec) == {"busy": f"HTTP {status}", "b": why, "c": why} and may_pass(why)
        assert rec["itemCount"] == 1 and rec["stats"]["hostPaused"] == 2 and "2 page(s) not asked" in rec["statusMessage"]
        # another run of this process does not ask either
        assert crawl(storage, [site.base + "/d"])["itemCount"] == 0 and site.pages() == ["/a", "/busy"]
        # once the pause is over, a resumed run asks for what it left out
        compliance._PAUSES.clear()
        site.answers["/busy"] = answer()
        again = run_actor("website-content-crawler", None, storage, run_id=rec["id"], allow_loopback=True)
        assert again["itemCount"] == 3 + (status != 403) and site.pages()[-2:] == ["/b", "/c"]


def test_a_pause_that_ends_during_the_run_is_over(monkeypatch):
    monkeypatch.setattr(compliance, "MAX_WAIT", 0.1)
    with RawSite({"/busy": later(429, 1)}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True, max_backoff=0.1)
        assert c.fetch(site.base + "/busy").status == 429 and c.fetch(site.base + "/a").blocked
        time.sleep(1.05)
        assert c.fetch(site.base + "/a").ok and site.pages() == ["/busy", "/a"]


def test_an_odd_page_does_not_pause_its_host():
    """Retry-After means something with "not now", not with "not here"."""
    with RawSite({"/gone": later(404, 3600), "/odd": later(429, "\u00b2".encode().decode("latin-1"))}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True, max_retries=0)
        assert [c.fetch(f"{site.base}/{p}").status for p in ("gone", "odd", "a")] == [404, 429, 200]


def test_a_replay_leaves_out_what_was_left_out_then(storage):
    with RawSite({"/busy": later(429, 3600)}) as site:
        rec = crawl(storage, [f"{site.base}/{p}" for p in ("a", "busy", "b")], archive=True)
    compliance._PAUSES.clear()
    out = replay(storage, rec["id"])
    side = Storage(out["storage"])
    new = side.load_run(out["replayId"])
    assert out["same"] == 1 and not (out["changed"] or out["onlyBefore"] or out["onlyAfter"] or out["notArchived"])
    assert new["stats"]["hostPaused"] == 1 and failures(side, new) == failures(storage, rec)


@pytest.mark.parametrize("status", [408, 425, 429, 500, 503])
def test_not_now_is_no_answer_about_robots_txt(status):
    """It was taken for "there is none", and everything was allowed."""
    asked = []

    def busy(site, conn):
        asked.append(1)
        conn.sendall(answer(status) if len(asked) < 3 else answer(200, b"User-agent: *\nDisallow: /a", "text/plain"))
    with RawSite({"/robots.txt": busy}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        assert c.fetch(site.base + "/a").error == "robots: disallowed by robots.txt" and c.fetch(site.base + "/b").ok
    with RawSite({"/robots.txt": answer(status)}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        res = c.fetch(site.base + "/a")
        assert res.error == f"robots: robots.txt unreachable (HTTP {status})" and may_pass(res.error)
        assert len(site.asked) == 3 and site.pages() == []


def test_a_robots_txt_that_asks_for_a_pause_or_is_withheld_allows_nothing():
    with RawSite({"/robots.txt": later(429, 600)}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        assert "HTTP 429" in c.fetch(site.base + "/a").error and "pause of 600 s" in c.fetch(site.base + "/b").error
        assert site.asked == ["/robots.txt"]
    compliance._PAUSES.clear()
    with RawSite({"/robots.txt": answer(451)}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        assert "HTTP 451: withheld for legal reasons" in c.fetch(site.base + "/a").error and site.pages() == []


# --- hosts ----------------------------------------------------------------------------------------

def test_an_allowed_host_cannot_send_a_run_elsewhere(storage):
    with RawSite() as other, RawSite({"/robots.txt": None}) as site:
        there = other.base.replace("127.0.0.1", "127.0.0.2")
        site.answers["/robots.txt"] = answer(302, b"", Location=there + "/robots.txt")
        rec = run_actor("read-page", {"startUrls": [site.base + "/a"], "minIntervalSecs": 0}, storage, allow_loopback=True,
                        allow_hosts=["127.0.0.1"])
        assert rec["itemCount"] == 0 and failures(storage, rec) == {
            "a": "robots: robots.txt unreachable (host not allowed: 127.0.0.2)"} and other.asked == site.pages() == []


def test_no_host_and_an_empty_name_do_not_mean_every_host(storage, capsys):
    from ww_scraper.__main__ import main
    assert host_list(None) is None and host_list([" A.test. ", "b.test"]) == {"a.test", "b.test"} and host_list([]) == set()
    with pytest.raises(ValueError, match="empty"):
        host_list(["a.test", " "])
    assert main(["mcp", "--allow-host", "", "--storage", str(storage.root)]) == 2
    assert "an allowed host is empty" in capsys.readouterr().err
    with RawSite() as site:
        rec = run_actor("read-page", {"startUrls": [site.base]}, storage, allow_loopback=True, allow_hosts=[])
        assert rec["itemCount"] == 0 and site.asked == []


def test_the_hosts_of_a_run_hold_for_media_and_for_its_own_session(storage, monkeypatch):
    from ww_scraper.actor import Actor

    class Direct(Actor):
        name = "test-direct"
        input_schema = {"properties": {"url": {"type": "string"}}}

        def run(self, ctx):
            with pytest.raises(requests.RequestException, match="host not allowed"):
                ctx.session.get(ctx.input["url"])
            ctx.push_data([{"ok": 1}])
    monkeypatch.setitem(ACTORS, Direct.name, Direct())
    with RawSite() as site:
        rec = run_actor("test-direct", {"url": site.base}, storage, allow_loopback=True, allow_hosts=["a.test"])
        assert rec["itemCount"] == 1 and site.asked == []
    rec = run_actor("media-collector", {"query": "q", "sources": ["met"]}, storage, allow_hosts=["a.test"])
    assert rec["status"] == "FAILED" and "host not allowed: collectionapi.metmuseum.org" in rec["statusMessage"]


# --- what an answer may cost ----------------------------------------------------------------------

def drip(piece, head=b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nTransfer-Encoding: chunked\r\n\r\n", secs=5):
    """Sends the same piece again and again, as fast as it is taken."""
    def send(site, conn):
        conn.sendall(head)
        end = time.monotonic() + secs
        while time.monotonic() < end:
            conn.sendall(piece)
            site.sent += len(piece)
    return send


NOTHING = zlib.compressobj(wbits=-15)
EMPTY = (NOTHING.compress(b"") + NOTHING.flush(zlib.Z_FULL_FLUSH)) * 4000
GZIP = (b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Encoding: gzip\r\nConnection: close\r\n\r\n"
        + gzip.compress(b"")[:10])
ENDLESS = {"headers behind the body": drip(b"X-More: " + b"y" * 990 + b"\r\n", secs=5,
                                           head=drip.__defaults__[0] + b"2\r\nok\r\n0\r\n"),
           "100 Continue": drip(b"HTTP/1.1 100 Continue\r\n\r\n" * 40, head=b""),
           "gzip blocks of nothing": drip(EMPTY, head=GZIP)}


@pytest.mark.parametrize("target", ["/a", "/robots.txt"])
@pytest.mark.parametrize("what", ENDLESS)
def test_an_answer_without_an_end_is_not_read_for_ever(storage, what, target):
    """The limit of bytes saw the content only, and these answers have none."""
    with RawSite({target: ENDLESS[what]}) as site:
        t0 = time.monotonic()
        rec = crawl(storage, [site.base + "/a"], maxBytes=100_000_000)
        assert time.monotonic() - t0 < 4 and rec["itemCount"] == 0 and rec["stats"]["bytes"] < 20_000_000
        assert site.sent < 40_000_000


UNREAD = {"many": answer(200, PAGE, **{f"X_{i}": "a" for i in range(100)}),
          "long": answer(200, PAGE, X_Long="a" * 70_000),
          "100 Continue": b"HTTP/1.1 100 Continue\r\n\r\n" * 50_000 + answer(200, PAGE)}


@pytest.mark.parametrize("what", UNREAD)
def test_headers_that_nobody_reads_are_asked_for_once(storage, what):
    """Python stops at 100 headers and at lines of 64 KB. That is the answer of the server and not the network: who asks
    again gets it again."""
    answered = UNREAD[what]
    with RawSite({"/a": answered}) as site:
        rec = crawl(storage, [site.base + "/a", site.base + "/b"])
        assert rec["itemCount"] == 1 and site.pages() == ["/a", "/b"] and rec["stats"]["retries"] == 0
        assert failures(storage, rec) == {"a": "too-large: too many headers, or too long ones"}
    with RawSite({"/robots.txt": answered}) as site:
        rec = crawl(storage, [site.base + "/a"])
        assert rec["itemCount"] == 0 and site.asked == ["/robots.txt"] and "more came than" in failures(storage, rec)["a"]


def test_the_budgets_of_a_run_hold_for_robots_txt(storage):
    big = answer(200, b"User-agent: *\nAllow: /\n#" + b"x" * 300_000, "text/plain")
    sites = [RawSite({"/robots.txt": big}) for _ in range(4)]
    urls = [site.base + "/a" for site in sites]
    try:
        rec = crawl(storage, urls)
        assert rec["stats"]["requests"] == 8 and rec["stats"]["bytes"] > 1_200_000
        assert crawl(storage, urls, maxRequests=3)["itemCount"] == 2
        assert crawl(storage, urls, maxBytes=500_000)["itemCount"] == 2
    finally:
        for site in sites:
            site.__exit__()


def test_a_replay_counts_the_requests_for_robots_txt_as_the_run_did(storage):
    with RawSite() as site:
        rec = crawl(storage, [f"{site.base}/{i}" for i in range(5)], archive=True, maxRequests=4)
    assert rec["itemCount"] == 3
    out = replay(storage, rec["id"])
    assert out["same"] == 3 and not out["onlyBefore"] and not out["onlyAfter"]
    assert Storage(out["storage"]).load_run(out["replayId"])["stats"]["requests"] == 4


def test_robots_files_of_many_hosts_do_not_fill_the_memory():
    text = b"User-agent: *\nDisallow: /x\n#" + b"x" * 100_000
    with RawSite({"/robots.txt": answer(200, text, "text/plain")}) as site:
        cache = RobotsCache(make_session(0, allow_loopback=True), allow_loopback=True)
        cache.max_held = 250_000
        for host in range(1, 6):
            cache.get(site.base.replace("127.0.0.1", f"127.0.0.{host}") + "/a") if host == 1 else cache._remember(
                f"http://h{host}", compliance.RobotsEntry("ok", text="y" * 100_000))
        assert list(cache._cache) == ["http://h4", "http://h5"] and cache._held == 200_000
        entry = cache.get(site.base + "/a")
        assert entry.text == "" and entry.size == len(text) and not entry.allowed(site.base + "/x")


def test_a_cut_robots_txt_ends_with_a_whole_line():
    """The end of "Disallow: /private/a" may be cut off, and that of "Allow: /private/a" as well: it would allow more."""
    text = b"User-agent: *\nDisallow: /p\nAllow: /p/open-to-all"
    with RawSite({"/robots.txt": answer(200, text, "text/plain")}) as site:
        cache = RobotsCache(make_session(0, allow_loopback=True), allow_loopback=True, max_bytes=len(text) - 11)
        assert not cache.get(site.base).allowed(site.base + "/p/other")


@pytest.mark.parametrize("raw", ["User-agent: *\nDisallow: /a".encode("utf-16"), b"\xef\xbb\xbfUser-agent: *\nDisallow: /a",
                                 "User-agent: *\nDisallow: /a".encode("utf-16-le"), b"User-agent: *\nDisallow: /a\0"])
def test_a_robots_txt_in_another_encoding_is_read(raw):
    with RawSite({"/robots.txt": answer(200, raw, "text/plain")}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        assert c.fetch(site.base + "/a").error == "robots: disallowed by robots.txt" and c.fetch(site.base + "/b").ok


# --- cookies --------------------------------------------------------------------------------------

def jar(url, *cookies):
    """The cookies a session keeps of an answer from this address."""
    session, resp = make_session(0), requests.Response()
    req = requests.Request("GET", url).prepare()
    from email.message import Message
    head = Message()
    for c in cookies:
        head["Set-Cookie"] = c
    resp.raw = type("Raw", (), {"_original_response": type("Msg", (), {"msg": head})()})()
    requests.cookies.extract_cookies_to_jar(session.cookies, req, resp.raw)
    return session


def sent(session, url):
    return session.prepare_request(requests.Request("GET", url)).headers.get("Cookie", "")


def test_a_cookie_goes_back_to_its_host_and_those_below_it():
    for wide in ("co.uk", ".co.uk", "github.io"):
        s = jar(f"https://shop.{wide.strip('.')}/", f"id=1; Domain={wide}")
        assert sent(s, f"https://other.{wide.strip('.')}/") == "" and sent(s, f"https://shop.{wide.strip('.')}/") == "id=1"
    s = jar("https://example.com/", "a=1; Domain=example.com", "b=2")
    assert sent(s, "https://www.example.com/") == "a=1" and sorted(sent(s, "https://example.com/").split("; ")) == ["a=1", "b=2"]


def test_a_cookie_cannot_break_a_header_or_grow_without_end():
    s = jar("https://a.test/", "bad=1\r2", "nul=1\x002", "long=" + "x" * 5000, "ok=1")
    assert sent(s, "https://a.test/") == "ok=1"
    assert len(jar("https://a.test/", *(f"c{i}=1" for i in range(500))).cookies) == compliance.MAX_COOKIES
