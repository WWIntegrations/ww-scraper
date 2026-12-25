"""A page of a crawl in the browser.

The crawler has fetched the page. Here a browser opens it (render.py) under the rules of the crawl: they
are asked before each of its requests, and each counts against the budgets of the run. Then what the
browser shows takes the place of the page. When a script or a <meta refresh> led the browser on to
another page, the result is that one, with its address, headers and robots tags, as if a redirect had
led there.
"""
from __future__ import annotations

import dataclasses
import hashlib
import threading

from . import render
from .address import absolute, brief, split
from .archive import NOT_KEPT, ArchivedResponse
from .compliance import HostPaused
from .crawler import read_head
from .extract import meta_robots

HALFWAY = "while a browser was loading a page: all that a page asks for counts"


class CrawlGate(render.Gate):
    """The rules of a crawl for one render. The first page is the one that the crawler has just read.

    A budget that is used up ends the run here and now, not after this page: a page with half of what it
    loads would look like a whole one. A resumed run reads it again."""

    def __init__(self, crawler, drawn):
        self.crawler, self.drawn = crawler, drawn
        self.refused = 0
        self.spent = False              # the budget of bytes ended while something was being loaded
        self._lock = threading.Lock()

    def page(self, url: str) -> str:
        c = self.crawler
        if self.drawn.requests:
            why = c._refusal("GET", url)[0]
            if c.robots.known(url):
                self.drawn.sites.append(url)
            if why:
                return self._no(why)
        self.go_on()
        try:
            c.session.limiter.wait(split(url).hostname or "")
        except HostPaused as e:
            return self._no(str(e))
        self._count()
        return ""

    def part(self, url: str) -> str:
        c = self.crawler
        if c._host_refused(url):
            return self._no("host not allowed")
        if c.robots.forbids(url):
            return self._no("robots: disallowed by robots.txt")
        self.go_on()
        self._count()
        return ""

    def answered(self, url: str, status: int, headers: list) -> None:
        self.crawler._heed(url, status, {name.lower(): value for name, value in headers}.get("retry-after"))

    def loaded(self, n: int) -> bool:
        """n more bytes came, in one of several threads. False: the run may not load any more."""
        self.crawler._inc("bytes", n)
        with self._lock:
            self.drawn.bytes += n
        ctx = self.crawler.ctx
        self.spent = self.spent or ctx is not None and ctx.used_up("maxBytes")
        return not self.spent

    def go_on(self) -> None:
        """Unless a budget is used up."""
        ctx = self.crawler.ctx
        if ctx is not None and (self.spent or ctx.used_up("maxRequests")):
            ctx.check_abort(HALFWAY)

    def _no(self, why: str) -> str:
        self.refused += 1
        return why

    def _count(self) -> None:
        self.drawn.requests += 1
        self.crawler._inc("requests")


def draw(crawler, res, drawn) -> None:
    """Put what the browser shows in the place of the page. A page that cannot be rendered stays as it was served.
    drawn: crawler.Drawn, told what happens as it does: the archive needs it also when the run ends in the middle."""
    if crawler.replay is not None:
        return _from_archive(crawler, res, drawn)
    asked, b = res.final_url, crawler.browser or {}
    before = render.visible_words(drawn.raw)
    gate = CrawlGate(crawler, drawn)
    try:
        out = render.render_page(
            asked, gate=gate, wait_ms=crawler.render_wait_ms, wait_for=b.get("waitForSelector") or None,
            actions=b.get("actions") or None, screenshot=b.get("screenshot") or None,
            image_format=b.get("format") or "png", pdf=bool(b.get("pdf")), accept_language=crawler.accept_language,
            allow_loopback=crawler.allow_loopback, allow_hosts=crawler.allow_hosts, max_bytes=crawler.max_bytes,
            check=crawler.session.limiter.check, on_bytes=gate.loaded,
            # a browser that has just started can spend the time of a page before its scripts ran: one that is
            # built by them, and has no more text than its HTML had, gets a longer time once
            enough=(lambda html: render.visible_words(html) > before) if render.needs_render(drawn.raw) else None)
    except render.RenderError as e:
        out, why = None, str(e)
    if gate.spent:                              # something is missing in what it shows
        gate.go_on()
    drawn.cut = False
    if out is None:
        crawler._inc("renderFailed")
        if crawler.log:
            crawler.log.warning(f"render failed for {asked}: {why}; using the raw HTML")
        return
    helped = render.visible_words(out.html) - before
    if gate.refused:
        crawler._inc("renderRefused", gate.refused)
    _report(crawler, asked, out, helped > 0)
    if crawler.render == "auto":
        crawler._auto_helped(asked, helped > 20)
    shown = out.pages[-1]
    if shown.body is not None:                  # not the page that was fetched
        _go_on(res, drawn, [page.url for page in out.pages if page.body is not None],
               ArchivedResponse(shown.status, shown.headers, shown.body))
    crawler._inc("rendered")
    _show(res, drawn, out.html.encode("utf-8"))
    if crawler.ctx is not None and (out.screenshot or out.pdf) and crawler._may_keep(res):
        _pictures(crawler, res, out, b.get("format") or "png")


def _show(res, drawn, html: bytes) -> None:
    res.served, res.body, res.rendered = meta_robots(drawn.raw), html, True


def _go_on(res, drawn, trail: list, answer) -> None:
    drawn.left, drawn.answer = dataclasses.replace(res, redirects=list(res.redirects)), answer
    drawn.trail = [absolute("", url) for url in trail]
    for here, there in zip([res.final_url, *drawn.trail], drawn.trail):
        if here != there:                       # a page that only loads itself again has not led anywhere
            res.redirects.append({"url": here, "status": 200, "location": there})
    res.final_url, res.status = drawn.trail[-1], answer.status_code
    read_head(res, answer)
    res.body = b"".join(answer.iter_content(1 << 20))
    drawn.raw = res.text()


def _from_archive(crawler, res, drawn) -> None:
    """The same in a replay: from what the run kept, nothing is opened."""
    archive, asked = crawler.replay, res.final_url
    said = archive.note(asked, "rendered")
    if said is None:                            # the run did not use a browser for it
        return crawler._inc("renderFailed")
    for name in ("requests", "bytes"):          # the budgets of the run end it at the same page
        crawler._inc(name, said[name])
    for url in said["sites"]:
        crawler.robots.get(url)
    if said["cut"]:
        if crawler.ctx is not None:
            crawler.ctx.check_abort(HALFWAY)
        return crawler._as_noted(res, NOT_KEPT)
    crawler._inc("rendered" if said["shown"] else "renderFailed")
    if not said["shown"]:
        return
    if said["trail"]:
        answer = archive.response("browser", said["trail"][-1])
        drawn.note = NOT_KEPT if answer is None else answer.note
        if answer is not None:
            _go_on(res, drawn, said["trail"], answer)
        if drawn.note:
            crawler._as_noted(res, drawn.note)
    if not drawn.note:
        html = archive.rendered(asked)
        if html is None:
            return crawler._as_noted(res, NOT_KEPT)
        _show(res, drawn, html.encode("utf-8"))
    elif not res.error:                         # it says noindex: what else it says was not kept
        _show(res, drawn, res.body)


def _report(crawler, url: str, out, helped: bool) -> None:
    if out.longer:
        crawler._inc("renderRetried" if helped else "renderEmpty")
    if not crawler.log:
        return
    for note in out.notes:
        crawler.log.info(f"render {url}: {note}")
    for why, (count, first) in out.refused.items():
        crawler.log.info(f"render {url}: {count} request(s) not made, {why}: {', '.join(map(brief, first))}"
                         + (" ..." if count > len(first) else ""))
    if out.longer and not helped:
        crawler.log.warning(f"render of {url} added no text, also after a longer wait; try waitForSelector")


def _pictures(crawler, res, out, image_format: str) -> None:
    stem = hashlib.sha256(res.final_url.encode("utf-8")).hexdigest()[:16]
    if out.screenshot:
        key = f"screenshot-{stem}.{'jpg' if image_format == 'jpeg' else 'png'}"
        crawler.ctx.kv.set(key, out.screenshot, f"image/{image_format}")
        res.artifacts["screenshotKey"] = key
        crawler._inc("screenshots")
    if out.pdf:
        key = f"page-{stem}.pdf"
        crawler.ctx.kv.set(key, out.pdf, "application/pdf")
        res.artifacts["pdfKey"] = key
