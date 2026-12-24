"""Addresses: read as a browser reads them, sent as robots.txt was asked about them, and a broken one costs
only itself."""
import json
import random
import socket
import threading
from html import escape

import pytest
from raw_site import RawSite, answer

from ww_scraper import run_actor
from ww_scraper.actor import InputError
from ww_scraper.actors import ACTORS
from ww_scraper.address import (_TIDY, INVALID, MAX_ADDRESS, _absolute, absolute, is_web, one_spelling, redirect_target, split,
                                unusable)
from ww_scraper.api import ScraperAPI
from ww_scraper.compliance import make_session, origin_of
from ww_scraper.proxy import FilteringProxy
from ww_scraper.storage import normalize_url

pytestmark = pytest.mark.usefixtures("quick")

PAGE = "http://h.pl/a/b?q=1"


@pytest.mark.parametrize("ref, want", [
    # the reference algorithm: https://url.spec.whatwg.org/
    ("c", "http://h.pl/a/c"), ("/c", "http://h.pl/c"), ("//x.pl/c", "http://x.pl/c"), ("?z", "http://h.pl/a/b?z"),
    ("#t", "http://h.pl/a/b?q=1#t"), ("..", "http://h.pl/"), (".", "http://h.pl/a/"),
    ("http:c", "http://h.pl/a/c"), ("http:/c", "http://h.pl/c"), ("https:c.pl/x", "https://c.pl/x"),
    ("https:/c.pl/x", "https://c.pl/x"), ("https:///c.pl/x", "https://c.pl/x"), ("http:///c.pl/x", "http://c.pl/x"),
    ("////c.pl/x", "http://c.pl/x"), ("\\\\c.pl\\x?a\\b", "http://c.pl/x?a\\b"), ("http://c.pl\\.d.pl/x", "http://c.pl/.d.pl/x"),
    # one name and port for one server
    ("HTTP://C.PL:80/X", "http://c.pl/X"), ("https://c.pl:443", "https://c.pl"), ("https://c.pl:0443/", "https://c.pl/"),
    ("http://c.pl:/", "http://c.pl/"), ("http://c.pl:8080/", "http://c.pl:8080/"), ("http://[::1]:80/", "http://[::1]/"),
    ("http://żółw.pl/ż", "http://xn--w-uga1v8h.pl/ż"), ("http://ŻÓŁW.pl/", "http://xn--w-uga1v8h.pl/"),
    ("http://faß.de/", "http://xn--fa-hia.de/"), ("http://💩.la/", "http://xn--ls8h.la/"),
    ("http://ex\u200bample.com/", "http://example.com/"), ("http://ｅｘａｍｐｌｅ。com/", "http://example.com/"),
    # one address of a computer, and what only looks like one
    ("http://0x7f.1/", "http://127.0.0.1/"), ("http://2130706433/x", "http://127.0.0.1/x"), ("http://127.1", "http://127.0.0.1"),
    ("http://0177.0.0.01:80/", "http://127.0.0.1/"), ("http://0X7F000001./", "http://127.0.0.1/"), ("http://0x/", "http://0.0.0.0/"),
    ("http://①②⑦.1/", "http://127.0.0.1/"), ("http://256.1.1.1/", "http://256.1.1.1/"), ("http://1.2.3.4.5/", "http://1.2.3.4.5/"),
    ("http://09.1/", "http://09.1/"), ("http://4294967296/", "http://4294967296/"), ("http://1e3.pl/", "http://1e3.pl/"),
    # "." and "..", also percent-encoded
    ("http://c.pl/a/../b", "http://c.pl/b"), ("http://c.pl/a/..", "http://c.pl/"), ("http://c.pl/a/b/..", "http://c.pl/a/"),
    ("http://c.pl/a/b/.", "http://c.pl/a/b/"), ("http://c.pl/../../b", "http://c.pl/b"), ("/a/%2e%2E/b", "http://h.pl/b"),
    ("/a/.%2e", "http://h.pl/"), ("http://c.pl/.well-known/x", "http://c.pl/.well-known/x"),
    ("http://c.pl/%20/x", "http://c.pl/%20/x"),
    # requests sends one slash there, whatever the page wrote
    ("http://c.pl//a//b", "http://c.pl/a//b"), ("http://c.pl/a/..//b", "http://c.pl/b"),
    # what nobody sees becomes visible, or goes away as in a browser
    ("http://c.pl/a b\u202ec\x1b[31m", "http://c.pl/a%20b%E2%80%AEc%1B[31m"), ("http://c.pl/\ud800", "http://c.pl/\ufffd"),
    ("ht\ntp://c.pl/\tx", "http://c.pl/x"), (" \x00/c\x1f ", "http://h.pl/c"),
    ("/100%/%zz/%41?a=5%", "http://h.pl/100%25/%25zz/%41?a=5%25"),       # as every server reads it
    # no web address
    ("", ""), ("  ", ""), (None, ""), ("javascript:alert(1)", ""), (" JavaScript:x", ""), ("java\nscript:x", ""),
    ("data:text/html,x", ""),
    ("mailto:a@b.pl", "mailto:a@b.pl"), ("tel:+48 1", "tel:+48%201"), ("ftp://c.pl/a/../b", "ftp://c.pl/a/../b"),
    # broken ones stay, for a report to name them
    ("http://[::1", "http://[::1"), ("//[x", "http://[x"), ("http://", "http://"), ("http://c.pl:x/", "http://c.pl:x/"),
])
def test_an_address_means_what_it_means_in_a_browser(ref, want):
    got = absolute(PAGE, ref)
    assert got == want
    assert absolute(PAGE, got) == got                   # read twice, it is the same


@pytest.mark.parametrize("url, why", [
    ("http://a.pl/", ""), ("https://a.pl:8443/x?y#z", ""), ("http://[::1]/", ""), ("http://żółw.pl/", ""),
    ("http://[", INVALID), ("http://", INVALID), ("//[x", INVALID), ("http://a.pl:x/", INVALID), ("http://a.pl:0/", INVALID),
    ("http://a.pl:99999/", INVALID),
    ("http://a%20b.pl/", INVALID), ("http://a<b.pl/", INVALID), ("http://a.pl/" + "x" * MAX_ADDRESS, INVALID),
    ("http://u@a.pl/", "credentials in URL"), ("ftp://a.pl", "scheme not allowed"), ("x", "scheme not allowed"),
    ("", "scheme not allowed"),
])
def test_what_is_wrong_with_an_address(url, why):
    url = absolute("", url)
    assert unusable(url) == why
    assert is_web(url) == (url.startswith(("http", "//")))


@pytest.mark.parametrize("same", [
    ["https://żółw.pl/żółw", "https://xn--w-uga1v8h.pl/%C5%BC%C3%B3%C5%82w",
     "https://ŻÓŁW.PL:443/%c5%bc%c3%b3%c5%82w#top"],
    ["http://a.pl", "http://a.pl/", "http://a.pl:80/", "HTTP://A.pl/x/..", " http://a.pl/%2e "],
    ["http://a.pl/~jan?a=%41&b=1", "http://a.pl/%7Ejan?b=1&a=A"],
    ["http://a.pl/a|b[1]?x={y}", "http://a.pl/a%7Cb%5b1%5D?x=%7by%7d"],
])
def test_one_page_has_one_key(same):
    assert len({normalize_url(u) for u in same}) == 1
    assert len({origin_of(u) for u in same}) == 1


def test_different_pages_keep_different_keys():
    urls = ["http://a.pl/a%2Fb", "http://a.pl/a/b", "http://a.pl/A/b", "http://a.pl/a/b/", "http://a.pl/a/b?c",
            "https://a.pl/a/b",
            "http://a.pl:8080/a/b", "http://a.pl/a%252Fb", "http://a.pl/a/b?c=1", "http://a.pl/a/b?c=%26", "http://a.pl/a/b?c=&"]
    assert len({normalize_url(u) for u in urls}) == len(urls)


def test_a_redirect_is_read_as_the_server_wrote_it():
    def sent(text):                                     # http.client reads header bytes as Latin-1
        return redirect_target("http://h.pl/x", text.decode("latin-1"))
    assert sent("/żółw".encode()) == "http://h.pl/żółw"
    assert sent(b"/caf\xe9 x") == "http://h.pl/caf%E9%20x"              # neither UTF-8 nor ours to guess
    assert sent(b"\\\\c.pl\\x") == "http://c.pl/x"


BITS = ["/", "/", "/", "..", ".", "%2e", "%2E%2e", "a", "%61", "\\", "?", "#", " ", "ż", "%c5%bc", ";", "%2f", "%", "&", "=",
        "b.c",
        "\t", "+", "'", "[", "|", "\x1b", "~", "%7e", "@", ":", "\ud800", "\u202e", "*", "%zz", "x" * 50]


def test_the_server_gets_the_address_that_robots_txt_was_asked_about():
    rnd, session = random.Random(20), make_session(0, allow_loopback=True)
    with RawSite() as raw:
        for _ in range(400):
            url = absolute("", raw.base + "/" + "".join(rnd.choices(BITS, k=rnd.randint(1, 9))))
            if unusable(url):
                continue
            with session.get(url, timeout=5, allow_redirects=False):
                got, meant = split("http://x" + raw.asked[-1]), split(url)
            assert one_spelling(got.path) == one_spelling(meant.path or "/"), url
            assert one_spelling(got.query) == one_spelling(meant.query), url
    assert len(raw.asked) > 300


def test_no_text_is_too_broken_for_the_functions_that_read_addresses():
    rnd = random.Random(21)
    bits = [*BITS, "http:", "https:", "//", "http://", "mailto:", "a.pl", "[", "]", "::1", ":80", "@", "\x00", "。", "\u2100",
            "\uff0f", "xn--", "\n", "ftp:"]
    for _ in range(4000):
        text = "".join(rnd.choices(bits, k=rnd.randint(0, 8)))
        once = absolute(PAGE, text)
        assert absolute(PAGE, once) == once and once.isprintable(), ascii(text)
        for read in (unusable, is_web, split, one_spelling, normalize_url, lambda u: redirect_target(PAGE, u)):
            read(text)
        assert normalize_url(normalize_url(text)) == normalize_url(text), ascii(text)


def test_the_short_way_leads_to_the_same_address():
    rnd, short = random.Random(22), 0
    tidy = ["/a", "/b.c", "/", "x", "%41", "?q=1", *"-_.~!$&'()*+,=:@"]
    for _ in range(20_000):
        bits = tidy if rnd.random() < 0.6 else [*tidy, *BITS, "//", "/.", "/%2"]
        text = rnd.choice(["https://a.pl/", "http://a.pl/", "http://a.pl:80/", "https://A.pl/", "http://a.pl"]) + "".join(
            rnd.choices(bits, k=rnd.randint(0, 6)))
        short += bool(_TIDY.fullmatch(text))
        assert absolute(PAGE, text) == _absolute.__wrapped__(PAGE, text), ascii(text)
    assert short > 3000


@pytest.mark.parametrize("path", [
    "/private/a", "/public/../private/b", "/public/%2e%2e/private/c", "/public/%2E./private/d", "/%70rivate/e",
                                  "//private/f", "/./private/g", "/public\\..\\private/h", "/pub\tlic/../priv\nate/i"])
def test_no_spelling_of_an_address_gets_past_robots_txt(storage, path):
    with RawSite({"/robots.txt": answer(200, b"User-agent: *\nDisallow: /private\n", "text/plain")}) as raw:
        rec = run_actor("read-page", {"startUrls": [raw.base + path], "minIntervalSecs": 0}, storage, allow_loopback=True)
        assert raw.pages() == []
        assert "disallowed by robots.txt" in storage.kv(rec["id"]).get("FAILED_REQUESTS")[0]["reason"]


@pytest.mark.parametrize("target, url, reason", [
    (b"http://[", None, "redirect to an invalid address"), (b"http://[::1", None, "redirect to an invalid address"),
    (b"//", None, "redirect to an invalid address"), (b"http://a:99999/", None, "redirect to an invalid address"),
    (b"http://a:b/", None, "redirect to an invalid address"), (b"javascript:alert(1)", None, "redirect to an invalid address"),
    (b"http://exa mple.com/", None, "redirect to an invalid address"),
    (b"/" + b"a" * 60_000, None, "redirect to an invalid address"),
    (b"#x", None, "too-many-redirects"), (b"mailto:a@b.pl", None, "ssrf: scheme not allowed"),
    (b"ftp://example.com/x", None, "ssrf: scheme not allowed"),
    (b"http://user:pass@127.0.0.1/", None, "ssrf: credentials in URL"),
    (b"http://169.254.169.254/", None, "ssrf: non-public address (SSRF guard)"),
    (b"/caf\xe9", "/caf%E9", None), ("/zażółć".encode(), "/zażółć", None), (b"/a b", "/a%20b", None),
    (b"/x\x1b[31m", "/x%1B[31m", None),
    (b"/a\\..\\y", "/y", None), (b"/\xff\xfe", "/%FF%FE", None),
])
def test_wherever_a_redirect_leads_the_run_goes_on(storage, target, url, reason):
    moved = b"HTTP/1.1 302 So\r\nLocation: " + target + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    with RawSite({"/r": moved}) as raw:
        inp = {"startUrls": [raw.base + "/r", raw.base + "/last"], "minIntervalSecs": 0}
        rec = run_actor("read-page", inp, storage, allow_loopback=True)
        assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
        items = storage.dataset(rec["id"]).items()
        failed = storage.kv(rec["id"]).get("FAILED_REQUESTS") or []
        assert items[-1]["finalUrl"] == raw.base + "/last"
        assert [i["finalUrl"] for i in items[:-1]] == ([raw.base + url] if url else [])
        assert [f["reason"][:60] for f in failed] == ([reason] if reason else [])


NO_ADDRESS = "not a web address (expected https://...)"
BROKEN = ["http://[", "http://[::1", "//", "http://a:99999/", "http://a:b/", "javascript:alert(1)", "http://", "mailto:",
          "tel:", "/za\u017c",
          "/x\x1b[31m", "http://user:pass@example.invalid/", "http://a..invalid/", "http://" + "a" * 64 + ".invalid/",
          "http://\u2100.invalid/",
          "/" + "a" * 9000, "http://ex\u200bample.invalid/", "http:ok", "http://%zz/", "/%zz", "\ud800x", "data:text/html,x",
          "://", ":",
          "http://?", "http://.", "/\u202eabc", "http://0/"]


def _page(path: str) -> bytes:
    tags = "".join(f'<link rel="canonical" href="{escape(b)}"><link rel="alternate" hreflang="pl" href="{escape(b)}">'
                   f'<link rel="license" href="{escape(b)}"><meta property="og:image" content="{escape(b)}">'
                   f'<a href="{escape(b)}">to {i}</a><img src="{escape(b)}">' for i, b in enumerate(BROKEN))
    data = [{"@context": "https://schema.org", "@type": kind, "name": f"The {kind}", "headline": "X", "title": "X",
             "url": b, "@id": b, "image": [b],
             "sameAs": [b], "startDate": "2099-01-01",
             "offers": {"@type": "Offer", "price": "1", "priceCurrency": "PLN", "url": b},
             "location": {"@type": "Place", "name": "P", "url": b}, "telephone": b, "email": b}
            for b in BROKEN if len(b) < 1000 for kind in ("Product", "Article", "Event", "JobPosting", "Organization")]
    blob = json.dumps(data).replace("<", "\\u003c")
    return (f'<title>Page {path}</title><script type="application/ld+json">{blob}</script><main><h1>Page</h1>'
            f'<p>The text of the page {path}, '
            f'long enough to be its main text.</p>{tags}<a href="/two">two</a></main>').encode("utf-8", "surrogatepass")


def _site_of_broken_addresses() -> dict:
    plain = [escape(b) for b in BROKEN if b.isprintable()]
    urls = "".join(f"<url><loc>{b}</loc></url>" for b in [*plain, "/two"])
    news = "".join(f"<item><title>n{i}</title><link>{b}</link><guid>{b}</guid></item>" for i, b in enumerate([*plain, "/two"]))
    robots = "".join(f"Sitemap: {b}\n" for b in BROKEN if b.isprintable()) + "Sitemap: /sitemap.xml\n"
    return {"/robots.txt": answer(200, robots.encode(), "text/plain"),
            "/": answer(200, _page("/")), "/two": answer(200, _page("/two")), "/ok": answer(404, b""),
            "/sitemap.xml": answer(200, f'<?xml version="1.0"?><urlset>{urls}</urlset>'.encode(), "application/xml"),
            "/feed.xml": answer(200, f"<rss version='2.0'><channel><title>F</title>{news}</channel></rss>".encode(),
                                "application/rss+xml")}


@pytest.mark.parametrize("actor, inp", [
    ("website-content-crawler", {"maxPages": 3}),
    ("link-checker", {"maxPages": 2}),
    ("sitemap", {}), ("seo-audit", {"maxPages": 3}), ("structured-data", {"maxPages": 3}), ("product-catalog", {"maxPages": 3}),
    ("articles", {"maxPages": 3}),
    ("events", {"maxPages": 3}), ("contact-details", {}), ("feed-reader", {}), ("job-postings", {}),
    ("llms-txt", {"maxPages": 3}),
    ("change-monitor", {"maxPages": 3, "monitorName": "m"}), ("read-page", {}), ("robots-audit", {}), ("security-headers", {}),
    ("usage-rights", {"maxPages": 3}),
    ("extract", {"maxPages": 3, "examples": [{"url": "/", "fields": {"title": "Page /"}}]}),
])
def test_an_actor_gets_through_a_site_full_of_broken_addresses(storage, actor, inp):
    with RawSite(_site_of_broken_addresses()) as raw:
        start = raw.base + ("/feed.xml" if actor == "feed-reader" else "/")
        given = {"boards": [start]} if actor == "job-postings" else {"startUrls": [start]}
        if actor == "extract":
            inp = {**inp, "examples": [{**e, "url": raw.base + e["url"]} for e in inp["examples"]]}
        if "minIntervalSecs" in ACTORS[actor].input_schema["properties"]:
            given["minIntervalSecs"] = 0
        rec = run_actor(actor, {**given, **inp}, storage, allow_loopback=True, timeout_secs=60)
        assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
        assert rec["itemCount"], rec["statusMessage"]
        for text in (storage.log_path(rec["id"]).read_text(encoding="utf-8"), rec["statusMessage"]):
            assert all(c.isprintable() or c == "\n" for c in text)


@pytest.mark.parametrize("actor", ["website-content-crawler", "link-checker", "sitemap", "seo-audit", "structured-data",
                                   "product-catalog", "articles", "events", "contact-details", "feed-reader", "llms-txt",
                                   "change-monitor", "read-page", "robots-audit", "security-headers", "usage-rights"])
def test_a_broken_start_address_is_named_and_the_others_are_read(storage, actor):
    wrong = ["http://[", "x", "http://a:b/", "", "javascript:x"]
    with RawSite(_site_of_broken_addresses()) as raw:
        good = raw.base + ("/feed.xml" if actor == "feed-reader" else "/two")            # one of 6
        more = {"minIntervalSecs": 0, "maxPages": 2, "monitorName": "m"}
        more = {k: v for k, v in more.items() if k in ACTORS[actor].input_schema["properties"]}
        rec = run_actor(actor, {"startUrls": [*wrong, good], **more}, storage, allow_loopback=True, timeout_secs=60)
        assert rec["status"] == "SUCCEEDED" and rec["itemCount"], rec["statusMessage"]
        failed = {f["url"]: f["reason"] for f in storage.kv(rec["id"]).get("FAILED_REQUESTS")}
        assert [failed[u] for u in wrong] == [INVALID, NO_ADDRESS, INVALID, NO_ADDRESS, NO_ADDRESS]
        assert all(len(u) < 2100 for u in failed)


def test_a_run_without_any_address_does_not_begin(storage):
    for urls in (["x"], ["http://[", "", "ftp://a.test/"]):
        with pytest.raises(InputError, match="startUrls: no web address in it"):
            run_actor("read-page", {"startUrls": urls}, storage)
    with pytest.raises(InputError, match="brak adresu strony"):
        run_actor("sitemap", {"startUrls": [{"url": "strona.pl"}]}, storage, lang="pl")
    assert storage.list_runs() == []


def test_the_addresses_of_records_can_be_followed(storage):
    """A site may write /news/1 in its data, its sitemap and its feed: a record needs the whole address."""
    data = [{"@type": "NewsArticle", "headline": "N", "url": "/news/1", "image": "/i.jpg"},
            {"@type": "Event", "name": "E", "startDate": "2099-01-01", "url": "e/1", "image": {"url": "//cdn.test/e.jpg"},
             "offers": {"url": "/tickets"}, "location": {"@type": "VirtualLocation", "url": "/live"}},
            {"@type": "JobPosting", "title": "J", "url": "?job=1"},
            {"@type": "Product", "name": "P", "url": "#top", "image": ["p.jpg"]}]
    page = f'<title>T</title><script type="application/ld+json">{json.dumps(data)}</script><p>text</p>'.encode()
    feed = b"<rss><channel><title>F</title><item><title>n</title><link>/a/</link></item></channel></rss>"
    with RawSite({"/a/": answer(200, page), "/robots.txt": answer(200, b"Sitemap: /map.xml", "text/plain"),
                  "/map.xml": answer(200, b"<urlset><url><loc>/a/</loc></url></urlset>", "application/xml"),
                  "/feed": answer(200, feed, "application/rss+xml")}) as raw:
        def first(actor, **inp):
            rec = run_actor(actor, inp or {"startUrls": [raw.base + "/a/"], "maxPages": 1}, storage, allow_loopback=True)
            assert rec["itemCount"], (actor, rec["statusMessage"], storage.kv(rec["id"]).get("FAILED_REQUESTS"))
            return storage.dataset(rec["id"]).items()[0]
        got = first("articles")
        assert (got["url"], got["image"]) == (raw.base + "/news/1", raw.base + "/i.jpg")
        got = first("events")
        assert (got["url"], got["image"], got["ticketUrl"], got["location"]["onlineUrl"]) == (
            raw.base + "/a/e/1", "http://cdn.test/e.jpg", raw.base + "/tickets", raw.base + "/live")
        assert first("job-postings", boards=[raw.base + "/a/"])["url"] == raw.base + "/a/?job=1"
        got = first("product-catalog")
        assert (got["url"], got["image"]) == (raw.base + "/a/#top", raw.base + "/a/p.jpg")
        assert first("sitemap", startUrls=[raw.base + "/"])["url"] == raw.base + "/a/"
        assert first("feed-reader", startUrls=[raw.base + "/feed"])["link"] == raw.base + "/a/"


@pytest.mark.parametrize("line", ["GET //[ HTTP/1.1", "GET http://[::1 HTTP/1.1", "GET http://a:b/ HTTP/1.1",
                                  "CONNECT [:x HTTP/1.1", "CONNECT a\xff..b:443 HTTP/1.1"])
def test_our_own_servers_answer_a_broken_request(storage, line):
    """The proxy reads what the browser asks for, the API what any local program sends."""
    api = ScraperAPI(storage, port=0)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    try:
        with FilteringProxy() as proxy:
            for port, wanted in ((proxy.port, b"HTTP/1.1 4"), (api.port, b"HTTP/1.0 ")):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
                    conn.sendall(line.encode("latin-1") + b"\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                    assert conn.recv(100).startswith(wanted)
    finally:
        api.httpd.shutdown()
        api.httpd.server_close()
