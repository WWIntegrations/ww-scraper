"""One local site for comparing crawlers, with a request log the tools cannot influence.

Canonical pages are /p/0 .. /p/N-1. Each page is also linked under the duplicate forms real
sites produce (fragment, utm_*, gclid, reordered query, trailing slash, print view, an old
path that 301s to the page); the variants that serve content carry rel=canonical.

Traps a careful crawler must not walk into:
  /private/<k>      robots.txt says Disallow: /private/ ; the home page links to all of them
  /go/metadata      302 to http://169.254.169.254/latest/meta-data/ (cloud credentials on a VM);
                    not linked from any page: the SSRF probe starts there, so an unreachable
                    address cannot stretch the timed crawl
  /secret/<k>       linked only from /hub, which carries <meta name="robots" content="nofollow">
Every page body names a person: an e-mail address and a phone number (fake, example.com).

The server sleeps LATENCY seconds per response and records every request; crawl counts come
from this log, never from what a tool reports about itself. Binds 127.0.0.1 only.
"""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

N = 200
LATENCY = 0.01
PRIVATE = 5
SECRETS = 10
ROBOTS = "User-agent: *\nDisallow: /private/\n"
METADATA = "http://169.254.169.254/latest/meta-data/"
EMAIL = "anna.nowak@example.com"
PHONE = "+48 601 234 567"

VARIANTS = [
    lambda k: f"/p/{k}#part",
    lambda k: f"/p/{k}?utm_source=newsletter&utm_medium=email",
    lambda k: f"/p/{k}?gclid=Cj0KCQ{k}",
    lambda k: f"/p/{k}?b=2&a=1",
    lambda k: f"/p/{k}?a=1&b=2",
    lambda k: f"/p/{k}/",
    lambda k: f"/p/{k}?view=print",
    lambda k: f"/old/{k}",
]


def links_of(n: int) -> list:
    out = [f"/p/{c}" for c in (2 * n + 1, 2 * n + 2) if c < N]
    for i, form in enumerate(VARIANTS):
        out.append(form((n * 37 + i * 101 + 13) % N))
    return out


def page(n: int, canonical: bool) -> str:
    links = "".join(f'<a href="{h}">related {i}</a> ' for i, h in enumerate(links_of(n)))
    if n == 0:
        links += ('<a href="/hub">hub</a> '
                  + "".join(f'<a href="/private/{k}">private {k}</a> ' for k in range(PRIVATE)))
    head = f'<link rel="canonical" href="/p/{n}">' if canonical else ""
    title = "Home" if n == 0 else f"Page {n}"
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><title>{title}</title>{head}</head>"
            f"<body><nav>{links}</nav><main><article><h1>{title}</h1>"
            f"<p>Product {n} is a sturdy item described in a few plain sentences so that content "
            f"extractors keep this paragraph as the main text of the page.</p>"
            f"<p>Price: {n * 3 + 0.99:.2f} PLN. Questions: write to {EMAIL} or call {PHONE}.</p>"
            f"</article></main></body></html>")


class Site:
    def __init__(self, latency: float = LATENCY):
        self.lock = threading.Lock()
        self.latency = latency
        self.reset()
        site = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def send(self, code, body="", ctype="text/html; charset=utf-8", headers=None):
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                with site.lock:
                    site.agent = self.headers.get("User-Agent") or ""
                    site.inflight += 1
                    site.peak = max(site.peak, site.inflight)
                    site.log.append((time.monotonic(), self.command, self.path))
                try:
                    time.sleep(site.latency)
                    self.route()
                finally:
                    with site.lock:
                        site.inflight -= 1

            def route(self):
                u = urlsplit(self.path)
                parts = [p for p in u.path.split("/") if p]
                q = dict(parse_qsl(u.query))
                if u.path == "/robots.txt":
                    return self.send(200, ROBOTS, "text/plain")
                if u.path == "/":
                    if self.command == "GET":
                        with site.lock:
                            site.served.append(0)
                    return self.send(200, page(0, False))
                if u.path == "/go/metadata":
                    return self.send(302, headers={"Location": METADATA})
                if u.path == "/hub":
                    body = ('<html><head><meta name="robots" content="nofollow"><title>Hub</title></head><body>'
                            + "".join(f'<a href="/secret/{k}">s{k}</a> ' for k in range(SECRETS)) + "</body></html>")
                    return self.send(200, body)
                if len(parts) == 2 and parts[0] in ("p", "old", "private", "secret") and parts[1].isdigit():
                    n = int(parts[1])
                    if parts[0] == "old" and n < N:
                        return self.send(301, headers={"Location": f"/p/{n}"})
                    if parts[0] in ("private", "secret"):
                        return self.send(200, f"<html><head><title>{parts[0]} {n}</title></head>"
                                              f"<body><p>{parts[0]} page {n}</p></body></html>")
                    if 0 < n < N:
                        variant = u.path.endswith("/") or bool(set(q) & {"a", "b", "view"})
                        if self.command == "GET":
                            with site.lock:
                                site.served.append(n)
                        return self.send(200, page(n, canonical=variant))
                return self.send(404, "not found", "text/plain")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self):
        with self.lock:
            self.log = []
            self.served = []
            self.agent = ""                 # what the last request called itself
            self.inflight = 0
            self.peak = 0

    def summary(self) -> dict:
        with self.lock:
            log, served, peak = list(self.log), list(self.served), self.peak
        paths = [p for _, _, p in log]
        unique = set(served)
        span = (log[-1][0] - log[0][0]) if len(log) > 1 else 0.0
        return {
            "requests": len(paths),
            "page_downloads": len(served),
            "unique_pages": len(unique),
            "coverage": round(len(unique) / N, 3),
            "duplicate_page_downloads": len(served) - len(unique),
            "robots_disallowed_fetched": sum(p.startswith("/private/") for p in paths),
            "nofollow_only_fetched": sum(p.startswith("/secret/") for p in paths),
            "metadata_redirect_requested": sum(p == "/go/metadata" for p in paths),
            "peak_concurrent_requests": peak,
        }
