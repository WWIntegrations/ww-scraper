"""Duplicate pages: normalised queue keys, the canonical-learning guard, and the crawl that uses both."""
import io
import random
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from raw_site import RawSite, answer

from ww_scraper.actor import run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.crawler import AHEAD, FetchResult, PoliteCrawler
from ww_scraper.dedupe import DuplicateGuard, fingerprint, same_page
from ww_scraper.storage import MemoryRequestQueue, Storage, normalize_url

B = "https://shop.example"


# --- queue keys ------------------------------------------------------------------------
def test_query_sorted_and_tracking_parameters_dropped():
    assert normalize_url(B + "/p?b=2&a=1") == normalize_url(B + "/p?a=1&b=2") == B + "/p?a=1&b=2"
    for t in ("utm_source=x&utm_medium=y", "gclid=1", "fbclid=1", "msclkid=1", "mtm_campaign=z", "_ga=1"):
        assert normalize_url(f"{B}/p?{t}") == B + "/p", t
    assert normalize_url(B + "/p?id=5&utm_source=x") == B + "/p?id=5"


def test_repeated_parameters_keep_their_order_and_encoding():
    assert normalize_url(B + "/s?q=a%20b&a=2&a=1") == B + "/s?a=2&a=1&q=a%20b"
    assert normalize_url(B + "/s?q=a+b") == B + "/s?q=a+b"


def test_trailing_slash_is_not_dropped_by_the_queue():
    assert normalize_url(B + "/a/") != normalize_url(B + "/a")


# --- guard -----------------------------------------------------------------------------
def test_a_page_reached_again_is_seen():
    g = DuplicateGuard()
    assert not g.register(B + "/old/1", B + "/p/1")
    assert g.seen(B + "/p/1") and g.seen(B + "/old/1")
    assert g.register(B + "/p/1#x")                      # same final page: a duplicate
    g.register(B + "/news", mark=fingerprint("News", "", "of today"))
    assert g.register(B + "/old/2", B + "/news", mark=fingerprint("News", "", "a minute later"))


def test_canonical_with_the_same_path_marks_a_variant_as_duplicate():
    g = DuplicateGuard()
    assert not g.register(B + "/p/1")
    assert g.register(B + "/p/1?view=print", canonical=B + "/p/1")


def test_parameter_is_learned_only_after_enough_agreeing_pages():
    g = DuplicateGuard(learn_after=3)
    for n in range(3):
        assert not g.seen(B + "/p/9?view=print") and g.key(B + "/p/9?view=print").endswith("view=print")
        g.register(f"{B}/p/{n}?view=print", canonical=f"{B}/p/{n}")
        assert g.key(f"{B}/p/9?view=print").endswith("print")         # nothing is known yet: its original was not read
        assert g.register(f"{B}/p/{n}")
    assert g.key(B + "/p/9?view=print") == B + "/p/9"
    assert g.key(B + "/p/9?view=reviews").endswith("view=reviews")     # what a value does is known of that value
    assert g.stats() == {"shop.example": ["view"]}


def test_a_parameter_with_any_value_is_learned_from_several_values():
    g = DuplicateGuard(learn_after=3)
    for n in range(3):
        g.register(f"{B}/p/{n}", canonical=f"{B}/p/{n}", mark=fingerprint("P", str(n), "alpha beta"))
        assert g.key(B + "/p/9?variant=77").endswith("variant=77")
        assert g.register(f"{B}/p/{n}?variant={n}", canonical=f"{B}/p/{n}", mark=fingerprint("P", str(n), "alpha beta"))
    assert g.key(B + "/p/9?variant=77") == B + "/p/9"


def test_a_parameter_the_site_keeps_in_its_canonical_is_never_learned():
    g = DuplicateGuard(learn_after=1)
    for n in range(5):
        g.register(f"{B}/item?id={n}", canonical=f"{B}/item?id={n}")     # self-canonical: id matters
        assert g.register(f"{B}/item?id={n}&ref=x", canonical=f"{B}/item?id={n}")
    assert g.key(B + "/item?id=7&ref=x") == B + "/item?id=7"    # ref learned
    assert g.key(B + "/item?id=7") == B + "/item?id=7"          # id never dropped


WORDS = [f"word{i}" for i in range(400)]


def _list(n):
    """Page n of a list: 40 words of the template, 60 of its own."""
    return fingerprint("Lamps", "Lamps", " ".join(WORDS[:40] + WORDS[40 + 60 * n:100 + 60 * n]))


@pytest.mark.parametrize("first", [1, 2])
def test_the_pages_of_a_list_that_call_the_list_their_original_are_not_dropped(first):
    """A common mistake of shop templates: rel=canonical without the page number."""
    g = DuplicateGuard()
    order = [first] + [n for n in range(1, 6) if n != first]
    url = {n: B + "/list" + (f"?page={n}" if n > 1 else "") for n in order}
    assert [g.register(url[n], canonical=B + "/list", mark=_list(n)) for n in order] == [False] * 5
    assert not g.seen(B + "/list?page=6") and not g.seen(B + "/shop?page=1") and g.stats() == {}
    assert g.register(B + "/list?sort=price", canonical=B + "/list", mark=_list(1))      # the same lamps in another order
    assert g.register(B + "/list?page=1", canonical=B + "/list", mark=_list(1))


def test_the_products_of_a_template_without_their_number_in_the_canonical_are_not_dropped():
    g = DuplicateGuard()
    shared = " ".join(WORDS)
    assert not any(g.register(f"{B}/product?id={n}", canonical=B + "/product",
                              mark=fingerprint("Shop", f"Lamp {n}", f"{shared} lamp {n}"))
                   for n in range(8))
    assert g.stats() == {}


def test_what_a_parameter_does_in_one_section_does_not_drop_the_pages_of_another():
    """The blog writes its first page as ?page=1 and calls /blog the original; the shop needs the number."""
    g = DuplicateGuard()
    for n in range(5):
        mark = fingerprint("Blog", str(n), f"posts {n}")
        g.register(f"{B}/blog/{n}", canonical=f"{B}/blog/{n}", mark=mark)
        assert g.register(f"{B}/blog/{n}?page=1", canonical=f"{B}/blog/{n}", mark=mark) or n > 2
    assert g.seen(B + "/blog/1?page=1") and g.key(B + "/blog/9?page=1") == B + "/blog/9"
    assert not g.seen(B + "/blog/1?page=2") and g.key(B + "/shop?page=2") == B + "/shop?page=2"


def test_the_fingerprint_tells_how_much_two_pages_have_in_common():
    text = " ".join(WORDS[:300])
    same = [text, text.upper(), " ".join(reversed(WORDS[:300])), " ".join(WORDS[:285]), " ".join(WORDS[:290] + WORDS[390:])]
    other = [" ".join(WORDS[:150] + WORDS[310:]), " ".join(WORDS[200:]), "", "word1 other words"]
    mark = fingerprint("T", "H", text)
    assert all(same_page(mark, fingerprint(" t", "h ", t)) for t in same)
    assert not any(same_page(mark, fingerprint("T", "H", t)) or same_page(fingerprint("T", "H", t), mark) for t in other)
    assert not same_page(mark, fingerprint("T", "Other", text)) and not same_page(mark, mark.partition(":")[0])
    assert same_page(fingerprint("T", "H", ""), fingerprint("T", "H", "")) and same_page(mark, "") and len(mark) < 400
    assert not same_page(mark, mark[:20] + ":x:%%") and not same_page("a:1", mark)          # a damaged journal


def test_canonical_to_another_path_is_not_trusted():
    """A site that points every page at its home page must not make pages look the same."""
    g = DuplicateGuard(learn_after=1)
    g.register(B + "/", canonical=B + "/")
    assert not g.register(B + "/about", canonical=B + "/")
    assert not g.register(B + "/contact", canonical=B + "/")
    assert not g.seen(B + "/pricing")


def test_canonical_on_another_host_is_not_trusted():
    g = DuplicateGuard(learn_after=1)
    g.register("https://mirror.example/p/1")
    assert not g.register(B + "/p/1", canonical="https://mirror.example/p/1")


@pytest.mark.parametrize("names, copy", [("", "/"), ("/", "")])
def test_what_a_slash_at_the_end_means_is_learned_per_host(names, copy):
    g = DuplicateGuard()
    for n in "123":
        assert g.key(B + "/p/9/") == B + "/p/9/"                # nobody has compared the two
        assert not g.register(f"{B}/p/{n}{copy}", canonical=f"{B}/p/{n}{names}", mark=mark(n))
        assert g.register(f"{B}/p/{n}{names}", canonical=f"{B}/p/{n}{names}", mark=mark(n))
    assert g.key(B + "/p/9/") == g.key(B + "/p/9") == B + "/p/9"
    assert g.key("https://other.example/p/9/") == "https://other.example/p/9/"
    assert not g.register(B + "/file.html", canonical=B + "/file.html", mark=mark("file"))      # that has no other way to end
    assert g.key(B + "/p/9/") == g.key(B + "/p/9")


# --- crawl -----------------------------------------------------------------------------
N = 12
VARIANTS = ("{}", "{}?view=print", "{}/", "{}?b=2&a=1", "{}?utm_source=x")


class _Shop:
    def __init__(self):
        self.pages = []
        self.jitter = 0
        shop = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urlsplit(self.path)
                time.sleep(random.random() * shop.jitter)
                parts = [p for p in u.path.split("/") if p]
                if u.path == "/robots.txt":
                    body, code, loc = "User-agent: *\n", 200, None
                elif len(parts) == 2 and parts[0] == "old":
                    body, code, loc = "", 301, f"/p/{parts[1]}"
                elif len(parts) == 2 and parts[0] == "p" and int(parts[1]) < N:
                    n = int(parts[1])
                    shop.pages.append(n)
                    variant = u.path.endswith("/") or bool(dict(parse_qsl(u.query)))
                    canon = f'<link rel="canonical" href="/p/{n}">' if variant else ""
                    links = "".join(f'<a href="{v.format(f"/p/{(n + i) % N}")}">x</a>'
                                    for i, v in enumerate(VARIANTS, start=1))
                    body, code, loc = (f"<html><head><title>P{n}</title>{canon}</head><body>"
                                       f'{links}<a href="/old/{(n + 7) % N}">old</a></body></html>'), 200, None
                else:
                    body, code, loc = "nf", 404, None
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html" if code != 404 else "text/plain")
                self.send_header("Content-Length", str(len(data)))
                if loc:
                    self.send_header("Location", loc)
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture(scope="module")
def shop():
    s = _Shop()
    yield s
    s.server.shutdown()


@pytest.mark.parametrize("concurrency", [1, 4])
def test_crawl_reports_each_page_once_and_fetches_few_duplicates(shop, concurrency):
    shop.pages.clear()
    seen = []
    c = PoliteCrawler(min_interval=0, allow_loopback=True)
    c.crawl([shop.base + "/p/0"], lambda res, req, doc: seen.append(doc.title if doc else None),
            max_pages=500, max_depth=10, queue=MemoryRequestQueue(), concurrency=concurrency)
    titles = [t for t in seen if t]
    assert sorted(titles) == sorted(f"P{n}" for n in range(N))       # every page, each once
    # 5 link forms per page: without the guard the crawl fetches 5 * N pages (next test);
    # with it only the few variants fetched while a rule is still being learned (three pages for
    # each of three rules), or that were already in flight, come on top of N
    assert len(shop.pages) <= 2.5 * N
    assert c.stats["duplicates"] > 0


@pytest.mark.parametrize("max_pages", [1, 6, 17, 40, 500])
@pytest.mark.parametrize("dedupe", [True, False])
def test_a_parallel_crawl_gives_the_same_pages_in_the_same_order(shop, max_pages, dedupe, monkeypatch):
    monkeypatch.setattr(shop, "jitter", 0.01)

    def crawl(workers):
        seen = []
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        count = c.crawl([shop.base + "/p/0", shop.base + "/old/3"],
                        lambda res, req, doc: seen.append((req["url"], res.final_url)),
                        max_pages=max_pages, max_depth=10, queue=MemoryRequestQueue(), concurrency=workers, dedupe=dedupe)
        return seen, count
    one = crawl(1)
    assert crawl(3) == one and crawl(16) == one


def test_a_slow_host_does_not_hold_up_the_others_nor_change_the_order(monkeypatch):
    others_done, fetched, order = threading.Event(), [], []

    def fetch(self, url, **kw):
        if "slow" in url:
            assert others_done.wait(10), "the other hosts waited for the slow one"
        else:
            fetched.append(url)
            if len(fetched) == 9:
                others_done.set()
        return FetchResult(url=url, final_url=url, status=200, content_type="text/html", body=b"<title>x</title>")
    monkeypatch.setattr(PoliteCrawler, "fetch", fetch)
    starts = ["https://slow.test/"] + [f"https://h{i}.test/" for i in range(9)]
    PoliteCrawler(min_interval=0).crawl(starts, lambda res, req, doc: order.append(req["url"]),
                                        max_pages=50, queue=MemoryRequestQueue(), concurrency=2)
    assert order == starts


def test_a_slow_page_does_not_leave_the_other_workers_idle_nor_let_them_run_far_ahead(monkeypatch):
    ahead, fetched, order = threading.Event(), [], []
    room = AHEAD * 4 - 1                                 # with 4 workers
    assert room > 4

    def fetch(self, url, **kw):
        if url.endswith("/slow"):
            assert ahead.wait(10), f"only {len(fetched)} pages were read behind the slow one"
            time.sleep(0.1)
            assert len(fetched) == room
        elif fetched or not url.endswith("/start"):
            fetched.append(url)
            if len(fetched) == room:
                ahead.set()
        links = "<a href=/slow>s</a>" + "".join(f"<a href=/{i}>{i}</a>" for i in range(20))
        body = f"<title>x</title>{links if url.endswith('/start') else ''}".encode()
        return FetchResult(url=url, final_url=url, status=200, content_type="text/html", body=body)
    monkeypatch.setattr(PoliteCrawler, "fetch", fetch)
    c = PoliteCrawler(min_interval=0)
    c.crawl(["https://a.test/start"], lambda res, req, doc: order.append((req["url"].rpartition("/")[2], res.error)),
            max_pages=50, queue=MemoryRequestQueue(), concurrency=4, dedupe=False)
    assert order == [("start", ""), ("slow", ""), *((str(i), "") for i in range(20))]


def test_a_parallel_crawl_that_fails_puts_every_request_back_in_order(shop, monkeypatch):
    monkeypatch.setattr(shop, "jitter", 0.01)
    queue, pages = MemoryRequestQueue(), []

    def on_page(res, req, doc):
        pages.append(req["url"])
        if len(pages) == 4:
            raise RuntimeError("stop")
    with pytest.raises(RuntimeError):
        PoliteCrawler(min_interval=0, allow_loopback=True).crawl(
            [shop.base + "/p/0"], on_page, max_pages=500, max_depth=10, queue=queue, concurrency=8, dedupe=False)
    left = [r["url"] for r in queue.list_requests(0, 1000) if not r["handled"] and r["url"] != pages[-1]]
    again = []
    while (r := queue.fetch_next()) is not None:
        again.append(r["url"])
    assert again == left


def test_dedupe_can_be_switched_off(shop):
    shop.pages.clear()
    seen = []
    c = PoliteCrawler(min_interval=0, allow_loopback=True)
    c.crawl([shop.base + "/p/0"], lambda res, req, doc: seen.append(doc.title if doc else None),
            max_pages=500, max_depth=10, queue=MemoryRequestQueue(), dedupe=False)
    assert len([t for t in seen if t]) == len(shop.pages) == 5 * N


def test_redirect_to_a_crawled_page_stops_before_the_second_hop(shop):
    c = PoliteCrawler(min_interval=0, allow_loopback=True)
    g = DuplicateGuard()
    g.register(shop.base + "/p/3")
    shop.pages.clear()
    res = c.fetch(shop.base + "/old/3", skip_target=g.seen)
    assert res.duplicate and res.error.startswith("duplicate:") and shop.pages == []


@pytest.mark.parametrize("stop_after", [3, 7, 11])
def test_a_resumed_crawl_remembers_the_pages_it_already_has(shop, tmp_path, stop_after):
    """A run stopped (or killed) halfway and resumed from its durable queue must not save a
    page again because the variant URLs still pending point at it."""
    st = Storage(tmp_path / "s")
    seen, said = [], []
    log = SimpleNamespace(info=said.append)
    on_page = lambda res, req, doc: seen.append(doc.title if doc else None)
    shop.pages.clear()
    PoliteCrawler(min_interval=0, allow_loopback=True, log=log).crawl(
        [shop.base + "/p/0"], on_page, max_pages=stop_after, max_depth=10, queue=st.queue("r1"))
    first = len([t for t in seen if t])
    resumed = PoliteCrawler(min_interval=0, allow_loopback=True, log=log)
    resumed.crawl([shop.base + "/p/0"], on_page, max_pages=500, max_depth=10, queue=Storage(tmp_path / "s").queue("r1"))
    titles = [t for t in seen if t]
    assert first > 0 and sorted(titles) == sorted(f"P{n}" for n in range(N))   # every page, once
    assert len(shop.pages) <= 2 * N
    assert sorted(line.split()[1] for line in said) == ["?a=1", "?b=2", "?view=print", "a"]     # a slash at the end: each once


# --- the original of a variant is read next ------------------------------------------------
def mark(name):
    return fingerprint(name, name, f"what {name} says")


def test_the_guard_asks_for_the_original_until_it_knows_what_a_parameter_means():
    g, base = DuplicateGuard(), "https://a.example"
    asked = []
    for n in range(6):
        url, original = f"{base}/p/{n}?view=print", f"{base}/p/{n}"
        if g.seen(url):
            continue
        assert not g.register(url, url, original, mark(f"P{n}"))
        if g.asks(url, original):
            asked.append(n)
            assert g.register(original, original, "", mark(f"P{n}"))       # it shows the same
    assert asked == [0, 1, 2] and g.seen(f"{base}/p/99?view=print") is False
    assert g.stats() == {"a.example": ["view"]}


def test_a_page_that_was_read_as_a_copy_is_read():
    g = DuplicateGuard()
    for n in (1, 2, 3, 7, 8):
        assert not g.register(f"{B}/p/{n}?view=print", "", f"{B}/p/{n}", mark(f"P{n}"))
    for n in (1, 2, 3):
        assert not g.seen(f"{B}/p/7") and not g.seen(f"{B}/p/{n}")          # nobody knows yet what view=print does
        assert g.register(f"{B}/p/{n}", "", "", mark(f"P{n}"))
    assert g.seen(f"{B}/p/7") and g.seen(f"{B}/p/7?view=print") and g.seen(f"{B}/p/8")
    assert not g.seen(f"{B}/p/9") and not g.seen(f"{B}/p/7?page=2") and not g.seen(f"{B}/p/7?view=reviews")
    g.register(f"{B}/p/9?view=print", "", "", mark("P9, printed"))
    assert g.seen(f"{B}/p/9") and g.seen(f"{B}/p/8")
    g._compared(f"{B}/p/9?view=print", f"{B}/p/9", False)                   # one page that is another one ends that
    assert not g.seen(f"{B}/p/7") and not g.seen(f"{B}/p/8")


def test_the_guard_does_not_ask_in_vain():
    g, base = DuplicateGuard(), "https://a.example"
    first = f"{base}/list?page=2"
    assert not g.register(first, first, f"{base}/list", mark("Page 2")) and g.asks(first, f"{base}/list")
    assert not g.register(f"{base}/list", "", "", mark("Page 1"))           # page=2 is no copy of the list
    for n in range(3, 9):
        url = f"{base}/other?page={n}"
        assert not g.register(url, url, f"{base}/other", mark(f"Page {n}")) and not g.asks(url, f"{base}/other")
    assert not g.asks(f"{base}/a?x=1", "") and not g.asks(f"{base}/a?x=1", "https://b.example/a")
    assert not g.asks(f"{base}/a?x=1", f"{base}/b") and not g.asks(f"{base}/a?x=1", f"{base}/a")    # never registered
    g = DuplicateGuard()
    for n, q in ("4", "z=4"), ("1", "a=1"), ("2", "a=2"), ("3", "a=3"):     # nor once the original has been read
        assert not g.register(f"{B}/p/{n}?{q}", canonical=f"{B}/p/{n}", mark=mark(n)) and g.asks(f"{B}/p/{n}?b=1", f"{B}/p/{n}")
        assert g.register(f"{B}/p/{n}", mark=mark(n)) and not g.asks(f"{B}/p/{n}?b=1", f"{B}/p/{n}")
    assert g.stats() == {"shop.example": ["a"]} and not any(g.asks(f"{B}/p/{n}?b=1", f"{B}/p/{n}") for n in "1234")


def test_two_copies_tell_what_the_parameters_of_both_mean():
    g = DuplicateGuard()
    for n in "123":
        assert not g.register(f"{B}/p/{n}?a={n}", canonical=f"{B}/p/{n}", mark=mark(n))
        assert g.register(f"{B}/p/{n}?b={n}", canonical=f"{B}/p/{n}", mark=mark(n))
    assert g.stats() == {"shop.example": ["a", "b"]} and g.seen(f"{B}/p/1")       # although no original was read


def test_the_guard_asks_for_few_originals_of_a_host():
    g = DuplicateGuard()
    asks = 0
    for n in range(100):                        # each with a parameter of its own
        url, original = f"https://a.example/p/{n}?x{n}=1", f"https://a.example/p/{n}"
        g.register(url, url, original, mark(f"P{n}"))
        asks += g.asks(url, original)
    assert asks == 20


def _crawl(site, start, workers, **more):
    seen, c = [], PoliteCrawler(min_interval=0, allow_loopback=True)
    c.crawl([site.base + start], lambda res, req, doc: seen.append((req["url"].removeprefix(site.base), req["depth"])),
            max_pages=more.pop("max_pages", 500), max_depth=20, queue=MemoryRequestQueue(), concurrency=workers, **more)
    return seen


def _site(pages):
    """pages: path -> (links, whether it names its path as the original). Whatever the query is, a path shows the same,
    but for ?page=. Everything else is a 404."""
    def page(server, conn):
        path, _, query = server.target.partition("?")
        if path not in pages:
            return conn.sendall(answer(404, b"nothing"))
        links, names = pages[path]
        title = f"{path} {query}" if query.startswith("page=") else path
        words = " ".join(f"{path.strip('/') or 'home'}-{i}" for i in range(30))
        conn.sendall(answer(200, f"<title>{title}</title>{f'<link rel=canonical href={path}>' if names else ''}<main><h1>{title}"
                                 f"</h1><p>{words}</p></main>{''.join(f'<a href={x}>x</a>' for x in links)}".encode()))
    return RawSite({"/robots.txt": answer(404, b""), None: page})


@pytest.mark.parametrize("workers", [1, 8])
def test_a_page_full_of_copies_costs_the_site_few_requests(workers):
    """The teasers on a home page say where the visitor came from, and the list below them has the plain addresses."""
    shop = [f"/p/{n}" for n in range(40)]
    with _site({"/": ([f"{p}?ref=home" for p in shop] + shop, False), **{p: ((), True) for p in shop}}) as site:
        seen = _crawl(site, "/", workers)
        assert len(seen) == 41
        # three pages in both ways, and what the workers had begun by then; 81 where nothing is read before its turn
        assert len(site.pages()) == 44 if workers == 1 else len(site.pages()) < 60


@pytest.mark.parametrize("max_pages", [3, 7, 500])
def test_the_order_does_not_depend_on_the_number_of_workers(max_pages):
    links = ("/gone", "/a?page=2", "/a?page=3", "/gone?x=1", "/moved", "/b?x=1", "/a", "/b", "/c?page=4", "/d")
    pages = {p: (links, True) for p in ("/", "/a", "/b", "/c", "/d")}
    with _site(pages) as site:
        site.answers["/moved"] = answer(301, b"", Location="/moved?view=full")      # and that one names /moved
        pages["/moved"] = (("/e",), True)
        one = _crawl(site, "/", 1, max_pages=max_pages)
        assert [url for url, _ in one][:4] == ["/", "/gone", "/a?page=2", "/a"][:max_pages]     # another page, and next
        assert _crawl(site, "/", 3, max_pages=max_pages) == one == _crawl(site, "/", 16, max_pages=max_pages)
        if max_pages == 500:
            assert sorted(url for url, _ in one) == sorted((
                "/", "/gone", "/a?page=2", "/a", "/a?page=3", "/gone?x=1", "/moved", "/b?x=1", "/c?page=4", "/d", "/e"))


def test_an_original_that_nobody_links_to_is_not_asked_for():
    with _site({"/": (("/a?x=1", "/b?x=1"), False), "/a": ((), True), "/b": ((), True)}) as site:
        assert [url for url, _ in _crawl(site, "/", 1)] == ["/", "/a?x=1", "/b?x=1"] == site.pages()


# --- what is known about the addresses of a site changes while it is crawled -----------------
def _taught(param):
    """A guard that knows from three pages that a parameter changes nothing, whatever its value."""
    g = DuplicateGuard()
    for n in "345":
        g.register(f"{B}/t/{n}", canonical=f"{B}/t/{n}", mark=mark(f"T{n}"))
        assert g.register(f"{B}/t/{n}?{param}={n}", canonical=f"{B}/t/{n}", mark=mark(f"T{n}"))
    assert g.seen(f"{B}/t/3?{param}=9")
    return g


def test_a_page_read_with_a_parameter_that_counts_after_all_is_not_the_page_without_it():
    g = _taught("id")
    assert not g.register(f"{B}/p/7?id=2", canonical=f"{B}/p/7?id=2", mark=mark("P7, second"))      # it says so itself
    assert g.seen(f"{B}/p/7?id=2") and not g.seen(f"{B}/p/7")
    g = _taught("id")
    assert not g.register(f"{B}/p/7?id=2", mark=mark("P7, second")) and g.seen(f"{B}/p/7")
    assert not g.register(f"{B}/p/8?id=2", canonical=f"{B}/p/8?id=2", mark=mark("P8, second"))      # another one says so
    assert g.seen(f"{B}/p/7?id=2") and not g.seen(f"{B}/p/7") and not g.seen(f"{B}/p/8")


def test_pages_read_before_the_slash_was_known_to_mean_nothing_count_without_it():
    g = DuplicateGuard()
    for url, names in ("/a/", "/a/"), ("/b", ""), ("/c/?id=1", "/c/?id=1"):
        assert not g.register(B + url, canonical=names and B + names, mark=mark(url))
    for n in "345":
        assert not g.seen(f"{B}/a") and not g.seen(f"{B}/b/")
        assert not g.register(f"{B}/t/{n}", canonical=f"{B}/t/{n}/", mark=mark(f"T{n}"))
        assert g.register(f"{B}/t/{n}/", canonical=f"{B}/t/{n}/", mark=mark(f"T{n}"))
    assert all(g.seen(B + url) for url in ("/a", "/a/", "/b", "/b/", "/c?id=1", "/c/?id=1", "/t/3", "/t/3/"))
    assert not g.seen(f"{B}/c") and not g.seen(f"{B}/c/?id=2")


def test_a_page_read_as_its_original_is_a_copy_again_when_the_parameter_counts_after_all():
    g = _taught("ref")
    assert not g.register(f"{B}/p/3?page=3&ref=d", canonical=f"{B}/p/3?page=3", mark=mark("P3, third"))
    assert g.seen(f"{B}/p/3?page=3")
    assert not g.register(f"{B}/p/9?ref=e", canonical=f"{B}/p/9?ref=e", mark=mark("P9, from e"))
    assert not g.seen(f"{B}/p/3?page=3")                                    # nobody knows any more whether it is the same
    assert g.register(f"{B}/p/3?page=3", canonical=f"{B}/p/3?page=3", mark=mark("P3, third"))       # it is


def test_a_host_that_goes_on_teaching_is_not_listened_to_for_ever():
    """With every thing it learns or takes back, the guard looks at all pages of the host again."""
    g = DuplicateGuard()
    for n in range(150):                        # a parameter of its own each time, that changes nothing with three values
        for v in "abc":
            assert not g.register(f"{B}/{n}/{v}", mark=mark(f"{n}{v}"))
            assert g.register(f"{B}/{n}/{v}?x{n}={v}", canonical=f"{B}/{n}/{v}", mark=mark(f"{n}{v}"))
    assert len(g.stats()["shop.example"]) == 100
    assert g.seen(f"{B}/7/a?x7=d") and not g.seen(f"{B}/120/a?x120=d") and g.seen(f"{B}/120/a?x120=a")
    assert not g.register(f"{B}/7/z?x7=d", canonical=f"{B}/7/z?x7=d", mark=mark("7z"))     # what it takes back counts
    assert not g.seen(f"{B}/7/a?x7=d")


def _told(pages):
    """pages: address -> (what it shows, the canonical address it names, links)"""
    return RawSite({"/robots.txt": answer(404, b""), **{at: answer(200, (
        f"<title>{shows}</title><link rel=canonical href='{names}'><main><h1>{shows}</h1><p>"
        f"{' '.join(f'{shows}{i}' for i in range(30))}</p>{''.join(f'<a href={x}>x</a>' for x in links)}</main>").encode())
        for at, (shows, names, links) in pages.items()}})


@pytest.mark.parametrize("workers", [1, 8])
def test_the_crawl_reads_a_page_although_it_took_a_variant_of_it_for_a_copy(workers):
    copies = {f"/t{n}{q}": (f"T{n}", f"/t{n}", ()) for n in "345" for q in ("", f"?id={n}")}
    with _told({"/": ("home", "/", [*copies, "/p?id=2", "/p"]), **copies,
                "/p?id=2": ("second", "/p?id=2", ()), "/p": ("first", "/p", ())}) as site:
        assert [url for url, _ in _crawl(site, "/", workers)] == ["/", "/t3", "/t4", "/t5", "/p?id=2", "/p"]


@pytest.mark.parametrize("workers", [1, 8])
def test_the_crawl_stores_a_page_once_that_it_read_before_the_slash_was_known_to_mean_nothing(workers):
    with _told({"/": ("home", "/", ["/a/", "/t3", "/t4", "/t5", "/a"]), "/a/": ("A", "/a/", ()), "/a": ("A", "/a/", ()),
                **{f"/t{n}": (f"T{n}", f"/t{n}/", ()) for n in "345"}}) as site:
        assert [url for url, _ in _crawl(site, "/", workers)] == ["/", "/a/", "/t3", "/t4", "/t5"]


def _html(title, canonical="", links=(), more="", words=""):
    words = words or " ".join(f"{title}{i}" for i in range(30))
    named = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    return answer(200, (f"<title>{title}</title>{named}{more}<main><h1>{title}</h1><p>{words}</p>"
                        + "".join(f'<a href="{x}">on</a>' for x in links) + "</main>").encode())


def _paths(site, queue=None, workers=1, max_pages=500):
    """What a crawl hands over, in order."""
    seen, c = [], PoliteCrawler(min_interval=0, allow_loopback=True)
    c.reads_noindex = False
    c.crawl([site.base + "/"], lambda res, req, doc: seen.append(req["url"].removeprefix(site.base)) if doc else None,
            max_pages=max_pages, max_depth=20, queue=queue or MemoryRequestQueue(), concurrency=workers)
    return seen


NOINDEX = '<meta name="robots" content="noindex">'


@pytest.mark.parametrize("workers", [1, 8])
def test_a_page_that_is_left_out_stands_for_no_other(storage, workers):
    """Print views often say noindex and name the page itself. What it says is stored from the page itself, then."""
    names = [f"/a{n}" for n in range(8)]
    pages = {name: _html(name[1:], name) for name in names}
    pages |= {f"{name}?view=print": _html(name[1:], name, more=NOINDEX) for name in names}
    pages["/a0/"] = _html("a0", "/a0", more=NOINDEX)
    pages["/old"] = answer(301, b"", location="/a0?view=print")
    order = ["/a0/", "/a0?view=print", "/a0", *(x for name in names[1:4] for x in (name + "?view=print", name)), "/old",
             *(x for name in names[4:] for x in (name, name + "?view=print"))]
    with RawSite(pages | {"/": _html("home", "/", order)}) as site:
        assert _paths(site, workers=workers) == ["/", *names]
        if workers == 1:                    # what view=print means is learned from them all the same
            assert site.pages() == ["/", "/a0/", "/a0", "/a0?view=print", *order[3:10], *names[4:]]
        for stop in 2, 5, 9:                # and a resumed run still knows what was left out
            first = _paths(site, storage.queue(f"r{stop}"), workers, max_pages=stop)
            assert first + _paths(site, storage.queue(f"r{stop}"), workers) == ["/", *names]
        rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/"], "maxConcurrency": workers,
                                                    "minIntervalSecs": 0}, storage, allow_loopback=True)
        assert [i["url"].removeprefix(site.base) for i in storage.dataset(rec["defaultDatasetId"]).items()] == ["/", *names]


@pytest.mark.parametrize("workers", [1, 8])
def test_a_page_whose_links_are_not_followed_stands_for_no_other(workers):
    """The way on from /b is found only by who reads /b itself, although its text is there already."""
    copies = {f"/t{n}{q}": _html(f"t{n}", f"/t{n}") for n in "345" for q in ("", "?view=print")}
    with RawSite({"/": _html("home", "/", [*copies, "/b?view=print", "/b"]), **copies, "/c": _html("c", "/c"),
                  "/b?view=print": _html("b", "/b", ["/c"], '<meta name="robots" content="nofollow">'),
                  "/b": _html("b", "/b", ["/c"])}) as site:
        assert _paths(site, workers=workers) == ["/", "/t3", "/t4", "/t5", "/b?view=print", "/c"]


def test_what_a_page_shows_counts_also_where_its_key_is_known():
    g = _taught("id")
    assert not g.register(f"{B}/p/7?id=2", mark=mark("P7, second"), left="nofollow") and not g.seen(f"{B}/p/7")
    assert not g.register(f"{B}/p/7", mark=mark("P7")) and g.stats() == {}          # and tells what id means


def test_a_page_that_is_left_out_is_not_read_again():
    g = DuplicateGuard()
    assert not g.register(f"{B}/old", f"{B}/a?view=print", f"{B}/a", mark("A"), "noindex")
    assert g.seen(f"{B}/a?view=print") and g.seen(f"{B}/old") and not g.seen(f"{B}/a")
    assert g.register(f"{B}/older", f"{B}/a?view=print", f"{B}/a", mark("A"), "noindex") and not g.seen(f"{B}/a")
    assert not g.register(f"{B}/a", canonical=f"{B}/a", mark=mark("A")) and g.seen(f"{B}/a")
    assert g.register(f"{B}/a?view=text", canonical=f"{B}/a", mark=mark("A"), left="noindex")     # the crawl has it


def test_a_slash_that_some_canonical_addresses_keep_is_not_dropped():
    said = []
    g = DuplicateGuard()
    g.log = SimpleNamespace(info=lambda line: said.append(line.removeprefix("shop.example: ").partition(" (")[0]))
    for n in "123":
        g.register(f"{B}/{n}/", canonical=f"{B}/{n}", mark=mark(n))
        assert g.register(f"{B}/{n}", canonical=f"{B}/{n}", mark=mark(n))
    assert g.key(f"{B}/docs/") == f"{B}/docs" and not g.seen(f"{B}/docs/")
    g.register(f"{B}/file.html", canonical=f"{B}/file.html", mark=mark("file"))         # says nothing about a slash
    assert not g.register(f"{B}/docs/", canonical=f"{B}/docs/", mark=mark("index"))
    assert not g.seen(f"{B}/docs") and not g.register(f"{B}/docs", canonical=f"{B}/docs", mark=mark("sheet"))
    assert g.seen(f"{B}/1") and g.seen(f"{B}/1/")                                       # that is one page still
    assert said == ["a slash at the end changes nothing in a page: addresses that differ in nothing else are read once",
                    "a slash at the end changes the page after all"]


def test_a_slash_that_the_canonical_address_leaves_out_wrongly():
    g = DuplicateGuard()
    assert not g.register(f"{B}/docs", canonical=f"{B}/docs", mark=mark("sheet"))
    assert not g.register(f"{B}/docs/", canonical=f"{B}/docs", mark=mark("index"))      # both were read, and they differ
    for n in "1234":
        g.register(f"{B}/{n}/", canonical=f"{B}/{n}", mark=mark(n))
    assert not g.seen(f"{B}/9/") and not g.register(f"{B}/9", mark=mark("9")) and not g.seen(f"{B}/9/")


@pytest.mark.parametrize("read", [("?page=2", "?page=3"), ("", "?page=2"), ("?page=2", "")])
def test_what_was_read_already_speaks_against_what_three_pages_teach(read):
    """The pages of the list name no canonical address, so nobody compared them. Three pages where page means nothing must
    not make them one."""
    g = DuplicateGuard()
    for q in read:
        assert not g.register(f"{B}/list{q}", mark=mark(f"list {q}"))
    for n in "456":
        g.register(f"{B}/{n}", mark=mark(n))
        assert g.register(f"{B}/{n}?page={n}", canonical=f"{B}/{n}", mark=mark(n))
    assert not g.seen(f"{B}/list?page=4") and g.stats() == {}


def test_what_was_read_already_is_asked_until_nothing_speaks_against_it():
    """That x matters shows at once, that y does only when the pages are told apart by x."""
    read = {"x=1&y=2": "A", "x=2&y=1": "A", "x=2&y=2": "B"}
    g = DuplicateGuard()
    for q, shows in read.items():
        assert not g.register(f"{B}/list?{q}", mark=mark(shows))
    for n in "456":
        g.register(f"{B}/{n}", mark=mark(n))
        g.register(f"{B}/{n}?x={n}&y={n}", canonical=f"{B}/{n}", mark=mark(n))
    assert g.seen(f"{B}/list?x=2&y=1") and all(g.seen(f"{B}/list?{q}") for q in read) and g.stats() == {}
    assert not g.seen(f"{B}/list?x=2&y=3")


def _late_canonicals():
    """Sixty plain pages, then eight that name no canonical address, then their print views, which do."""
    plain, names = [f"/f{n}" for n in range(60)], [f"/a{n}" for n in range(8)]
    return ({"/": _html("home", links=["/c", *plain, *names, *(f"{x}?view=print" for x in names)]), "/c": _html("c", "/c"),
             **{x: _html(x[1:]) for x in plain + names}, **{f"{x}?view=print": _html(x[1:], x) for x in names}},
            ["/", "/c", *plain, *names])


def test_copies_are_known_also_on_a_site_that_names_canonical_addresses_late(tmp_path):
    pages, expected = _late_canonicals()
    with RawSite(pages) as site:
        assert _paths(site) == expected
        first = _paths(site, Storage(tmp_path).queue("r"), max_pages=5)
        assert first + _paths(site, Storage(tmp_path).queue("r")) == expected


def test_a_resumed_crawl_knows_long_addresses_whole(tmp_path):
    long = "/s?q=" + "a" * 2100
    pages = {"/": _html("home", links=[long + "1", "/go"]), long + "1": _html("one"),
             "/go": answer(301, b"", location=long + "1")}
    with RawSite(pages) as site:
        first = _paths(site, Storage(tmp_path).queue("r"), max_pages=2)
        assert first + _paths(site, Storage(tmp_path).queue("r")) == ["/", long + "1"]


def test_a_page_cannot_fill_the_journal_with_its_canonical_address(tmp_path):
    with RawSite({"/": _html("home", "/?" + "x" * 500_000)}) as site:
        assert _paths(site, Storage(tmp_path).queue("r")) == ["/"]
    assert Storage(tmp_path).queue("r").file.stat().st_size < 2000


def test_the_guard_says_what_it_learns_and_what_it_takes_back():
    said = []
    g = DuplicateGuard()
    g.register(f"{B}/0?mail=a%0Ab", canonical=f"{B}/0/", mark=mark("0"))        # nothing is known yet
    g.log = SimpleNamespace(info=lambda line: said.append(line.removeprefix("shop.example: ").partition(" (")[0]))
    alike = "changes nothing in a page: addresses that differ in nothing else are read once"
    for n in "123":
        for q in "/", "", f"/?view=print&sort={n}", "/?mail=a%0Ab":
            g.register(f"{B}/{n}{q}", canonical=f"{B}/{n}/", mark=mark(n))
    assert said == [f"{what} {alike}" for what in ("a missing slash at the end", "?sort=...", "?view=print", "?mail=a%0Ab")]
    said.clear()
    g.register(f"{B}/4/?sort=9&view=full", canonical=f"{B}/4/?sort=9&view=full", mark=mark("4"))
    assert said == ["?sort=... changes the page after all"]                      # of view=full nobody had said anything


def test_what_the_crawl_took_for_a_copy_is_in_the_log_and_can_be_read(storage, quick):
    copies = {f"/t{n}{q}": (f"T{n}", f"/t{n}", ()) for n in "345" for q in ("", f"?id={n}")}
    with _told({"/": ("home", "/", [*copies, "/p", "/p?id=2"]), **copies,
                "/p": ("first", "/p", ()), "/p?id=2": ("second", "/p", ())}) as site:       # nobody could know that
        def run(**more):
            log = io.StringIO()
            rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/"], **more}, storage, allow_loopback=True,
                            log_stream=log)
            items = storage.dataset(rec["defaultDatasetId"]).items()
            return [i["url"].removeprefix(site.base) for i in items], "?id=... changes nothing in a page" in log.getvalue()
        assert run() == (["/", "/t3", "/t4", "/t5", "/p"], True)
        assert run(everyAddress=True) == (["/", *copies, "/p", "/p?id=2"], False)


def test_every_actor_that_follows_links_can_be_told_to_read_every_address():
    for name, actor in ACTORS.items():
        fields = actor.input_schema["properties"]
        assert ("everyAddress" in fields) == ("maxDepth" in fields), name


class _AnySite(PoliteCrawler):
    """A crawler and a site made at random. What an address shows depends on its number and on the parameters that count:
    never, always, or with one value only. Some addresses lead to another one, some to nothing, and with some parameters a
    page asks to be left out or its links not to be followed. The canonical addresses are right, or wrong in one of the ways
    templates are."""
    PARAMS = {"view": "ab", "sort": "abc", "page": "abc", "id": "abc", "ref": "abc"}

    def __init__(self, seed, names):
        super().__init__(min_interval=0)
        self.reads_noindex = False
        rng = random.Random(seed)
        self.seed, self.names, self.numbers = seed, names, range(rng.randint(3, 10))
        self.counts = {p: rng.choice(["", values, rng.choice(values)]) for p, values in self.PARAMS.items()}
        self.gone = {n for n in self.numbers[1:] if rng.random() < .1}
        moved = {n for n in self.numbers[1:] if n not in self.gone and rng.random() < .1}
        self.moved = {n: rng.choice([m for m in self.numbers if m not in self.gone | moved]) for n in sorted(moved)}
        self.slash = rng.choice(["", "", "/"])                  # where it means nothing, half of the links have one
        self.says = {p: rng.choice(["", "", "", "noindex", "nofollow", "noindex nofollow"]) for p in (*self.PARAMS, "/")}
        self.asked = []

    def leads_to(self, url):
        p = urlsplit(url)
        number = int(p.path.strip("/"))
        return p._replace(path=f"/{self.moved[number]}").geturl() if number in self.moved else url

    def shows(self, url):
        """The number and the parameters that count, None where there is nothing."""
        p = urlsplit(url)
        number = int(p.path.strip("/"))
        if number not in self.gone:
            return number, *(x for x in sorted(parse_qsl(p.query)) if x[1] in self.counts[x[0]])

    def asks_for(self, url):
        p = urlsplit(url)
        return " ".join(self.says[x] for x in (*dict(parse_qsl(p.query)), *"/" * p.path.endswith("/")))

    def links(self, shown):
        rng = random.Random(f"{self.seed} {shown}")
        for _ in range(rng.randint(1, 7)):
            params = rng.sample(sorted(self.PARAMS), rng.choice([0, 0, 1, 1, 1, 2]))
            query = "&".join(f"{p}={rng.choice(self.PARAMS[p])}" for p in params)
            yield f"{B}/{rng.choice(self.numbers)}{rng.choice(['', self.slash])}{'?' * bool(query)}{query}"

    def canonical(self, url, shown):
        right = f"{B}/{shown[0]}{self.slash}" + "?" * (len(shown) > 1) + "&".join(map("=".join, shown[1:]))
        return {"right": right, "path only": url.partition("?")[0], "itself": url, "home": B + "/0", "none": ""}[self.names]

    def fetch(self, url, skip_target=None, **more):
        self.asked.append(url)
        at = self.leads_to(url)
        res = FetchResult(url=url, final_url=at, status=200 if self.shows(at) else 404, content_type="text/html")
        if at != url:
            res.redirects.append({"url": url, "status": 301, "location": at})
            if skip_target(at):
                res.duplicate, res.error = True, "duplicate"
            else:
                self.asked.append(at)
        return res

    def page(self, res):
        shown = self.shows(res.final_url)
        return SimpleNamespace(title=str(shown), headings={}, markdown=" ".join(f"{shown}{i}" for i in range(30)),
                               links=[{"url": u} for u in self.links(shown)], canonical=self.canonical(res.final_url, shown),
                               **{word: word in self.asks_for(res.final_url) for word in ("nofollow", "noindex")})

    def stored(self, workers):
        self.asked, seen = [], []
        self.crawl([B + "/0"], lambda res, req, doc: seen.append((req["url"], doc and self.shows(res.final_url))),
                   max_pages=5000, max_depth=100, queue=MemoryRequestQueue(), concurrency=workers, parse=self.page)
        return seen

    def everything(self):
        """What somebody finds who follows every link, and does what the pages ask for."""
        found, todo, been = set(), [B + "/0"], set()
        for url in todo:
            at = self.leads_to(url)
            shown = self.shows(at)
            if shown and at not in been:
                been.add(at)
                if "noindex" not in self.asks_for(at):
                    found.add(shown)
                if "nofollow" not in self.asks_for(at):
                    todo += self.links(shown)
        return found


@pytest.mark.parametrize("names", ["right", "path only", "itself", "home", "none"])
def test_no_page_of_any_site_is_lost_and_none_is_stored_twice(names):
    for seed in range(60):
        site = _AnySite(f"{names} {seed}", names)
        one = site.stored(1)
        assert len(set(site.asked)) == len(site.asked), seed
        stored = Counter(shown for _, shown in one if shown)
        assert set(stored) == site.everything(), seed
        if names == "right":
            assert max(stored.values()) == 1, (seed, stored.most_common(3))
        assert site.stored(3) == one == site.stored(8), seed
