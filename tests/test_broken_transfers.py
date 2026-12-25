"""A server that breaks the connection in the middle of a page costs that page, not the run."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ww_scraper.actor import run_actor
from ww_scraper.archive import Storage, replay

HOME = b"<title>Home page here</title><main><p>text</p>" + b"".join(
    b"<a href='/%s'>x</a>" % p for p in (b"cut", b"chunk", b"gzip", b"once", b"ok")) + b"</main>"


@pytest.fixture
def broken():
    hits = {}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            n = hits[self.path] = hits.get(self.path, 0) + 1
            head, body, cut = {"Content-Type": "text/html"}, HOME, False
            if self.path == "/robots.txt":
                head["Content-Type"], body = "text/plain", b"User-agent: *\n"
            elif self.path == "/cut" or (self.path == "/once" and n == 1):
                head["Content-Length"], body, cut = "5000", b"<title>half a pa", True
            elif self.path == "/chunk":
                head["Transfer-Encoding"], body, cut = "chunked", b"5\r\n<titl\r\n", True
            elif self.path == "/gzip":
                head["Content-Encoding"], body = "gzip", b"not gzip!"
            if not cut:
                head["Content-Length"] = str(len(body))
            self.send_response(200)
            for k, v in head.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = cut

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", hits
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("workers", [1, 4])
def test_one_broken_page_does_not_fail_the_run(broken, storage, monkeypatch, workers):
    monkeypatch.setattr("ww_scraper.crawler.PoliteCrawler._sleep", lambda self, s: None)
    base, hits = broken
    rec = run_actor("website-content-crawler", {"startUrls": [base + "/"], "minIntervalSecs": 0, "maxConcurrency": workers},
                    storage, allow_loopback=True, options={"archive": True})
    assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
    urls = [i["url"] for i in storage.dataset(rec["id"]).iter_items()]
    assert urls == [base + "/", base + "/once", base + "/ok"]         # half a page is never an item
    failed = {f["url"]: f["reason"] for f in storage.kv(rec["id"]).get("FAILED_REQUESTS")}
    assert set(failed) == {base + p for p in ("/cut", "/chunk", "/gzip")}
    assert "broken in the middle" in failed[base + "/cut"] and "decompressed" in failed[base + "/gzip"]
    assert hits["/cut"] > 1 and hits["/once"] == 2 and hits["/gzip"] == 1    # a bad encoding is not a broken line

    out = replay(storage, rec["id"])
    assert out["same"] == 3 and out["notArchived"] == 0 and not out["onlyBefore"]
    side = Storage(out["storage"])
    assert side.kv(out["replayId"]).get("FAILED_REQUESTS") == storage.kv(rec["id"]).get("FAILED_REQUESTS")
