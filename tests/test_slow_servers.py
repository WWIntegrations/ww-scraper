"""A server decides what it sends and how slowly, a run decides how long and how much it takes: the limits of
a run hold at every place where it waits."""
import socket
import threading
import time

import pytest
from raw_site import KeptAlive, RawSite, answer

from ww_scraper import mcp_tools, run_actor
from ww_scraper.compliance import make_session
from ww_scraper.crawler import PoliteCrawler
from ww_scraper.mcp import MCPServer
from ww_scraper.proxy import FilteringProxy

LONG = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 100000\r\nConnection: close\r\n\r\n"


def dripping(start: bytes, chunk: bytes):
    def send(raw, conn):
        conn.sendall(start)
        raw.drip(conn, chunk)
    return send


@pytest.mark.parametrize("answers", [
    {"/slow": dripping(b"HTTP/1.1 200 OK\r\nX-Long: ", b"a")},
    {"/slow": dripping(b"", b"HTTP/1.1 100 Continue\r\n\r\n")},
    {"/slow": dripping(LONG, b"a")},
    {"/robots.txt": dripping(LONG, b"a")},
    {"/slow": dripping(b"HTTP/1.1 302 So\r\nLocation: /slow\r\nX-Long: ", b"a")},
], ids=["headers", "100-continue", "body", "robots.txt", "redirect"])
def test_a_dripping_server_does_not_outlast_the_run(storage, answers):
    with RawSite(answers) as raw:
        began = time.monotonic()
        rec = run_actor("read-page", {"startUrls": [raw.base + "/slow"], "minIntervalSecs": 0}, storage, allow_loopback=True,
                        options={"timeoutSecs": 1})
        assert rec["status"] == "TIMED-OUT"
        assert time.monotonic() - began < 3


@pytest.mark.parametrize("silent", ["name server", "handshake"])
def test_a_run_waits_for_no_connection_longer_than_it_may_take(storage, monkeypatch, authority, silent):
    """Nobody can interrupt getaddrinfo, and a server that says nothing to a TLS greeting cost the connect timeout."""
    ask = socket.getaddrinfo

    def slow(host, *args, **more):
        if host == "slow.example":
            time.sleep(6)
        return ask(host, *args, **more)
    monkeypatch.setattr(socket, "getaddrinfo", slow)
    with socket.create_server(("127.0.0.1", 0)) as server:              # takes the connection and says nothing
        url = "http://slow.example/" if silent == "name server" else "https://127.0.0.1:%d/" % server.getsockname()[1]
        began = time.monotonic()
        rec = run_actor("read-page", {"startUrls": [url], "minIntervalSecs": 0}, storage, allow_loopback=True,
                        options={"timeoutSecs": 1})
        assert rec["status"] == "TIMED-OUT" and time.monotonic() - began < 3


def test_an_aborted_run_does_not_wait_for_the_rest_of_an_answer(storage):
    stop = threading.Event()
    with RawSite({"/slow": dripping(LONG, b"a")}) as raw:
        threading.Timer(0.6, stop.set).start()
        began = time.monotonic()
        rec = run_actor("read-page", {"startUrls": [raw.base + "/slow"], "minIntervalSecs": 0}, storage, allow_loopback=True,
                        abort_event=stop)
        assert rec["status"] == "ABORTED"
        assert time.monotonic() - began < 2


@pytest.mark.parametrize("answers, reason", [
    ({"/slow": dripping(b"HTTP/1.1 200 OK\r\nX-Long: ", b"a")}, "timeout: headers not complete after 1 s"),
    ({"/slow": dripping(LONG, b"a")}, "timeout: body not complete after 1 s"),
], ids=["headers", "body"])
def test_one_answer_has_one_deadline(answers, reason):
    with RawSite(answers) as raw:
        crawler = PoliteCrawler(min_interval=0, allow_loopback=True, timeout=0.5, body_timeout=1, max_retries=2)
        began = time.monotonic()
        assert crawler.fetch(raw.base + "/slow").error == reason
        assert time.monotonic() - began < 3                         # and it is not asked again


def test_a_silent_server_costs_the_read_timeout():
    with RawSite({"/silent": lambda raw, conn: raw._over.wait(20)}) as raw:
        crawler = PoliteCrawler(min_interval=0, allow_loopback=True, timeout=0.5, body_timeout=9, max_retries=0)
        began = time.monotonic()
        res = crawler.fetch(raw.base + "/silent")
        assert "timeout" in res.error.lower() and time.monotonic() - began < 2


def test_the_body_of_a_redirect_is_not_downloaded(storage):
    chunk = b"10000\r\n" + b"x" * 65536 + b"\r\n"
    endless = dripping(b"HTTP/1.1 302 So\r\nLocation: /page\r\nTransfer-Encoding: chunked\r\n\r\n", chunk)
    with RawSite({"/r": lambda raw, conn: endless(raw, conn)}) as raw:
        began = time.monotonic()
        rec = run_actor("read-page", {"startUrls": [raw.base + "/r"], "minIntervalSecs": 0}, storage, allow_loopback=True)
        assert storage.dataset(rec["id"]).items()[0]["finalUrl"] == raw.base + "/page"
        assert time.monotonic() - began < 2 and raw.sent < 2_000_000


KEEP = {"Connection": "keep-alive"}
CHUNKED = b"HTTP/1.1 302 So\r\nLocation: /page\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\n\r\n"


@pytest.mark.parametrize("first, connections", [
    (answer(302, b"", Location="/page", **KEEP), 1),
    (answer(302, b"<p>It has moved.</p>", Location="/page", **KEEP), 1),
    (CHUNKED, 1),
    (answer(503, b"<p>Busy.</p>", Retry_After="0", **KEEP), 1),
    (answer(302, b"x" * 40_000, Location="/page", **KEEP), 2),
], ids=["empty", "short", "chunked", "busy", "long"])
def test_a_short_answer_nobody_reads_does_not_cost_a_connection(first, connections):
    answers = {"/robots.txt": [answer(404, b"none", **KEEP)], "/r": [first, answer(**KEEP)], "/page": [answer(**KEEP)],
               "/file": [answer(200, b"%PDF", "application/pdf", **KEEP)]}
    with KeptAlive(answers) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True, backoff_base=0)
        assert c.fetch(site.base + "/r").ok
        assert c.fetch(site.base + "/file").error == "content-type: application/pdf" and c.fetch(site.base + "/page").ok
        assert site.connections == connections


def test_a_redirect_that_drips_is_waited_for_a_second_at_most():
    slow = dripping(b"HTTP/1.1 302 So\r\nLocation: /page\r\nContent-Length: 9999\r\n\r\n", b"x")
    with RawSite({"/r": slow}) as raw:
        began = time.monotonic()
        assert PoliteCrawler(min_interval=0, allow_loopback=True).fetch(raw.base + "/r").ok
        assert time.monotonic() - began < 2


def test_a_body_after_head_is_not_taken_for_the_next_answer():
    def head(raw, conn):
        said, _, body = answer(200, **KEEP).partition(b"\r\n\r\n")
        conn.sendall(said + b"\r\n\r\n")
        time.sleep(0.05)
        conn.sendall(body)
    with KeptAlive({"/robots.txt": [answer(404, b"", **KEEP)], "/a": [head], "/b": [head]}) as site:
        c = PoliteCrawler(min_interval=0, allow_loopback=True)
        assert [c.fetch(site.base + p, method="HEAD", accept_types=None).status for p in ("/a", "/b", "/a")] == [200] * 3
        assert c.stats.get("retries", 0) == 0


def test_requests_follows_no_redirect_behind_the_guard():
    """session.get() with redirects allowed would go to the next address without robots.txt and the pace."""
    with RawSite({"/r": answer(302, b"", Location="/page")}) as raw:
        session = make_session(0, allow_loopback=True)
        with session.get(raw.base + "/r", timeout=5, allow_redirects=False) as got:
            assert got.status_code == 302 and got.next is None
        assert raw.asked == ["/r"]


def test_every_byte_counts_also_of_a_page_that_is_not_kept(storage):
    big = answer(200, b"<p>" + b"x" * 400_000, Content_Length=None)     # its size is not known before
    with RawSite({f"/{i}": big for i in range(6)}) as raw:
        inp = {"startUrls": [f"{raw.base}/{i}" for i in range(6)], "minIntervalSecs": 0, "maxBytesPerPage": 200_000}
        rec = run_actor("read-page", inp, storage, allow_loopback=True, options={"maxBytes": 390_000})
        assert rec["statusMessage"] == "stopped at maxBytes=390000"
        assert len(raw.pages()) == 2 and rec["stats"]["bytes"] >= 400_000    # one may cost 128 KB more: Python 3.14 reads ahead


def test_the_proxy_of_the_browser_counts_what_passes_through_it():
    with RawSite({"/": answer(200, b"<p>x</p>" * 1000)}) as raw:
        port, got = int(raw.base.rpartition(":")[2]), []
        with FilteringProxy(allow_loopback=True, loopback_port=port, on_bytes=got.append) as proxy:
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as conn:
                conn.sendall(f"GET {raw.base}/ HTTP/1.1\r\nHost: a\r\n\r\n".encode())
                size = sum(len(part) for part in iter(lambda: conn.recv(65536), b""))
        assert size > 8000 and sum(got) == size == proxy.bytes


def test_a_broken_robots_txt_is_no_permission(storage):
    cut = LONG.replace(b"text/html", b"text/plain") + b"User-agent: *\nDisallow: /private\n"
    with RawSite({"/robots.txt": cut}) as raw:
        rec = run_actor("read-page", {"startUrls": [raw.base + "/page"], "minIntervalSecs": 0}, storage, allow_loopback=True)
        assert raw.pages() == [] and rec["status"] == "FAILED"
        assert "robots.txt not read" in storage.kv(rec["id"]).get("FAILED_REQUESTS")[0]["reason"]


# --- pages read for a model ------------------------------------------------------------------

def test_pages_nobody_waits_for_keep_their_place(storage, monkeypatch):
    monkeypatch.setattr(mcp_tools, "MAX_READS", 2)
    monkeypatch.setattr(mcp_tools, "READ_WAIT", 1)
    server = MCPServer(storage)
    server.launcher.allow_loopback = True
    with RawSite({f"/{i}": dripping(LONG, b"a") for i in range(2)}) as raw:
        said = []

        def read(name):
            try:
                said.append(server.call_tool("read_page", {"page": f"{raw.base}/{name}"})["title"])
            except mcp_tools.ToolError as e:
                said.append(str(e))
        readers = [threading.Thread(target=read, args=(i,)) for i in range(2)]
        for r in readers:
            r.start()
        for r in readers:
            r.join()
        assert len(said) == 2 and all("is still being read" in s for s in said)
        read("page")                                    # both places are taken by pages that go on
        assert said[-1].startswith("busy: 2 pages are being read")
        assert "/page" not in raw.asked
        server.stop(3)
        for _ in range(100):
            if not server._reads:
                break
            time.sleep(0.05)
        monkeypatch.setattr(mcp_tools, "READ_WAIT", 20)
        read("page")
        assert said[-1] == "A page"
