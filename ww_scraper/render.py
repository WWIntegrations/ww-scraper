"""JavaScript rendering with a locally installed Chrome or Chromium, and pictures of pages.

render_page(url) opens the page in a headless browser with a throwaway profile, lets its scripts
work for a bounded time and returns the resulting DOM as HTML. It is off by default
(`"render": true` in an actor input turns it on).

The rules of the crawler hold for the browser too. Before every request it makes, the browser
stops and the gate is asked (see Gate):
- where a page goes on to by itself (a redirect that only browsers get, a script, a click) passes
  the same checks as a redirect: host list, private addresses, robots.txt, the pace of the host;
- what a page loads besides (scripts, styles, data, frames) obeys each robots.txt that the run has
  read, its own site's first of all. That of another host, a CDN for example, is not asked for;
- each request and each byte counts. All of them go through ww_scraper/proxy.py, which refuses
  private, loopback and link-local addresses, and whatever no page has asked for.
The browser announces the same honest User-Agent as the crawler; nothing is done to look like a
person or to get past a block.

Images, films and sound are loaded only when a picture of the page is wanted. What a page reports
(beacons), loads for later (prefetch) or wants to install (service workers) is never sent for.
"""
from __future__ import annotations

import base64
import dataclasses
import json
import os
import re
import shlex
import shutil
import tempfile
import time

from .address import split, unusable
from .cdp import MAX_MESSAGE, CDPError, PipeBrowser
from .compliance import USER_AGENT
from .proxy import UNASKED, FilteringProxy

_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
)
MAX_PAGES = 10              # pages that one page may lead the browser through; then it has to stay where it is
MAX_PARTS = 2000            # requests for what a page loads besides
STUCK_SECS = 10.0           # nothing happens for so long, and the page still waits for something it loads
RESERVE_SECS = 5.0          # of the time for a page, kept for reading what it has become
STEPS = 4                   # a frame is drawn so often while the time of a page passes
FRAME_SECS = 0.5            # a frame takes a sixtieth of a second; now and then none comes
PAGE_TYPES = ("text/html", "application/xhtml+xml")
# With BackForwardCache the clock of a page never ends once a script went on to another page; with
# HttpsUpgrades the browser asks for other addresses than the crawler has checked.
_OFF = "BackForwardCache,DnsOverHttps,HttpsUpgrades,MediaRouter,OptimizationHints,Translate,WebRtcHideLocalIpsWithMdns"
_NEVER = ("Ping", "CSPViolationReport", "Prefetch")
_PIXEL = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"      # a transparent GIF of one pixel


class RenderError(RuntimeError):
    pass


def find_browser():
    """Path of a usable browser binary, or None. $WW_SCRAPER_CHROME overrides the search."""
    override = os.environ.get("WW_SCRAPER_CHROME")
    for cand in ((override,) if override else _CANDIDATES):
        if not cand:
            continue
        path = cand if os.path.isabs(cand) else shutil.which(cand)
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _lang_flags(accept_language: str) -> list:
    if not accept_language:
        return []
    first = accept_language.split(",")[0].split(";")[0].strip()
    return [f"--accept-lang={accept_language}", *([f"--lang={first}"] if first else [])]


def _flags(profile: str, proxy_port: int, accept_language: str = "", extra=()) -> list:
    """Browser flags shared by every render: a throwaway profile that never touches the user's keychain,
    every connection through the filtering proxy, no other way out, the crawler's honest User-Agent and,
    when asked, the run's Accept-Language. extra: the user's own (WW_SCRAPER_CHROME_ARGS)."""
    off = [_OFF, *(flag.partition("=")[2] for flag in extra if flag.startswith("--disable-features="))]
    return [*_lang_flags(accept_language), "--headless=new", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions", "--disable-sync",
            "--disable-component-extensions-with-background-pages", "--use-mock-keychain", "--password-store=basic",
            "--disable-background-networking", "--disable-component-update",
            "--disable-domain-reliability", "--metrics-recording-only", "--mute-audio",
            "--hide-scrollbars", f"--user-data-dir={profile}",
            f"--proxy-server=http://127.0.0.1:{proxy_port}",
            "--proxy-bypass-list=<-loopback>",        # loopback goes through the proxy too
            # nothing may leave the browser except through the proxy: no WebRTC/UDP, no
            # QUIC, and no name resolution of its own (the proxy resolves and validates)
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--disable-quic", "--disable-features=" + ",".join(off),
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            f"--user-agent={USER_AGENT}", f"--window-size={VIEWPORT[0]},{VIEWPORT[1]}",
            *(flag for flag in extra if not flag.startswith("--disable-features="))]


# --- what a run may ask of the browser -----------------------------------------------------

MAX_ACTIONS = 20
MAX_WAIT_MS = 15000
MAX_SELECTOR = 300
MAX_SHOT_HEIGHT = 16384
VIEWPORT = (1280, 800)
TALL = 10_000               # nobody looks and nobody scrolls: what a page loads further down, it loads at once
ACTIONS_HELP = ('allowed actions: {"click": "<css selector>"}, {"scroll": "bottom" or pixels}, '
                '{"wait": milliseconds <= 15000}, {"waitForSelector": "<css selector>"}')


def validate_actions(actions) -> list:
    """Errors for a browserActions list (empty when it is fine). Only clicks, scrolls and
    waits exist: no typing, no form filling, no script of the caller's own."""
    if actions in (None, []):
        return []
    if not isinstance(actions, list) or len(actions) > MAX_ACTIONS:
        return [f"browserActions: expected a list of at most {MAX_ACTIONS} actions"]
    errors = []
    for i, act in enumerate(actions):
        if not isinstance(act, dict) or len(act) != 1:
            errors.append(f"browserActions[{i}]: one action per object; {ACTIONS_HELP}")
            continue
        (kind, arg), = act.items()
        if kind in ("click", "waitForSelector"):
            if not isinstance(arg, str) or not arg.strip() or len(arg) > MAX_SELECTOR:
                errors.append(f"browserActions[{i}].{kind}: expected a CSS selector")
        elif kind == "scroll":
            if arg != "bottom" and not (isinstance(arg, int) and not isinstance(arg, bool) and 0 <= arg <= 100000):
                errors.append(f"browserActions[{i}].scroll: expected \"bottom\" or pixels")
        elif kind == "wait":
            if not (isinstance(arg, int) and not isinstance(arg, bool) and 0 <= arg <= MAX_WAIT_MS):
                errors.append(f"browserActions[{i}].wait: expected milliseconds up to {MAX_WAIT_MS}")
        else:
            errors.append(f"browserActions[{i}]: unknown action {kind!r}; {ACTIONS_HELP}")
    return errors


class Gate:
    """Asked before each request of the browser, in the order they are made. The crawler puts its rules
    here; this one lets everything through (the proxy still refuses private addresses)."""

    def page(self, url: str) -> str:
        """The browser is to open this page: first the one it was started for, then each one that leads on to.
        Returns why it may not, "" when it may. It can take its time: the page waits."""
        return ""

    def part(self, url: str) -> str:
        """The page loads this: a script, a style, data, a frame. Returns what page() does."""
        return ""

    def answered(self, url: str, status: int, headers: list) -> None:
        """What a server said when the browser asked for a page. headers: [(name, value)]."""


@dataclasses.dataclass
class Shown:
    """A page that the browser has opened, and how the server answered. body: as served; None for the page
    that the browser was started for."""
    url: str
    status: int
    headers: list
    body: bytes = None


class RenderResult:
    """html: the DOM. pages: what the browser went through (Shown); the last one is what html, screenshot and
    pdf show. refused: why -> (how many requests of the page, the first of their addresses); a page that it leads
    on to and that was not opened is in notes. longer: it needed more time than wait_ms. hosts: whom the browser
    connected to; denied: what the proxy refused."""
    __slots__ = ("html", "screenshot", "pdf", "notes", "pages", "refused", "longer", "hosts", "denied")

    def __init__(self):
        self.html, self.screenshot, self.pdf, self.longer = "", None, None, False
        self.notes, self.pages, self.refused, self.hosts, self.denied = [], [], {}, [], []

    def refuse(self, url: str, why: str) -> None:
        count, first = self.refused.get(why, (0, ()))
        self.refused[why] = count + 1, (*first, url)[:3]


class _Visit:
    """One page in the browser, with what it loads and where it goes on to.

    The clock of the page is not the one on the wall: it stands still while something is loaded, and jumps to
    the next timer when there is nothing else to do. So three seconds of a page take as long as its work does,
    on any machine. They pass in steps, each followed by a frame, because what a page loads or moves on sight
    needs one. With live they are seconds: for pictures, clicks, and selectors that are waited for."""

    def __init__(self, browser, gate, proxy, out, wait_ms: int, live: bool, pictures: bool):
        self.b, self.gate, self.proxy, self.out = browser, gate, proxy, out
        self.wait_ms, self.live, self.pictures = max(1, int(wait_ms)), live, pictures
        self.next = None                # Shown: answered, not on the screen yet
        self.moving = False             # a page is on its way
        self.loaded = self.done = False
        self.asked = self.parts = self.events = 0
        self.why = ""                   # the first page did not come
        self.step = self.step_ms = self.before = 0
        self.policy, self.drawing = "", None        # drawing: since when a frame is waited for
        self.waiting, self.endless = {}, set()      # requests without an answer yet; those for data that had none for long
        self.target = browser.send("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.session = browser.send("Target.attachToTarget", {"targetId": self.target, "flatten": True})["sessionId"]
        for event, handler in (("Fetch.requestPaused", self._paused), ("Page.frameNavigated", self._opened),
                               ("Page.loadEventFired", self._loaded), ("Emulation.virtualTimeBudgetExpired", self._expired),
                               ("Page.frameStoppedLoading", self._stopped), ("Page.javascriptDialogOpening", self._dialog),
                               ("Inspector.targetCrashed", self._crashed), ("Network.webSocketCreated", self._socket),
                               ("Network.loadingFinished", self._ended), ("Network.loadingFailed", self._ended)):
            browser.on(event, handler)
        # asked of the browser, not of the tab: so it holds for frames of other sites, workers and the icon as well
        browser.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}, {"urlPattern": "*", "resourceType": "Document",
                                                                         "requestStage": "Response"}]})
        browser.send("Browser.setDownloadBehavior", {"behavior": "deny"})
        self._do("Page.enable")
        self._do("Network.enable", {"maxTotalBufferSize": 0})
        if pictures:                                # a page that prints itself would be in the way of our own printing
            self._do("Page.addScriptToEvaluateOnNewDocument", {"source": "window.print = () => {}"})
        self._tall(VIEWPORT[1])

    def _do(self, method: str, params: dict = None) -> dict:
        return self.b.send(method, params, self.session)

    def _tall(self, height: int) -> None:
        self.b.post("Emulation.setDeviceMetricsOverride", {"width": VIEWPORT[0], "height": height, "deviceScaleFactor": 1,
                                                           "mobile": False}, self.session)

    # -- what the browser asks ----------------------------------------------------------------
    def _paused(self, p: dict) -> None:
        url, kind = p["request"]["url"], p.get("resourceType", "")
        main = kind == "Document" and p.get("frameId") == self.target
        if "responseStatusCode" in p or "responseErrorReason" in p:
            return self._answered(p, url) if main else self._go_on(p)
        if split(url).scheme not in ("http", "https"):
            return self._go_on(p)                   # data: and blob: are in the page already
        if main:
            self.asked += 1
            why = self.gate.page(url) if self.asked <= MAX_PAGES else f"the page goes on and on, {MAX_PAGES} pages so far"
            self.moving = not why
            if why:
                return self._stay(p, url, why)
        else:
            asks = {k.lower(): v for k, v in p["request"].get("headers", {}).items()}
            icon = kind == "Other" and asks.get("accept", "").startswith("image/")
            if kind in _NEVER or "sec-purpose" in asks or "service-worker" in asks:
                return self._fail(p)
            if icon or kind == "Image" and not self.pictures:
                return self._pixel(p, asks)
            if (kind in ("Media", "TextTrack") and not self.pictures
                    or asks.get("accept") == "text/event-stream" and not self.live):
                return self._fail(p)
            self.parts += 1
            why = ("it did not end the first time" if url.partition("?")[0] in self.endless else
                   self.gate.part(url) if self.parts <= MAX_PARTS else f"more than {MAX_PARTS} requests")
            if why:
                self.out.refuse(url, why)
                return self._fail(p)
            if p.get("networkId"):
                self.waiting[p["networkId"]] = url.partition("?")[0] if kind in ("Fetch", "XHR") else ""
        self.events += 1
        self.proxy.expect(url)
        self._go_on(p)

    def _go_on(self, p: dict) -> None:
        self.b.post("Fetch.continueRequest", {"requestId": p["requestId"]})

    def _fail(self, p: dict, reason: str = "BlockedByClient") -> None:
        self.b.post("Fetch.failRequest", {"requestId": p["requestId"], "errorReason": reason})

    def _pixel(self, p: dict, asks: dict) -> None:
        """Nobody looks at the page, so an image is one pixel: its scripts go on as if the real one had come."""
        self.events += 1
        headers = {"Content-Type": "image/gif", "Access-Control-Allow-Origin": asks.get("origin", "*"),
                   "Access-Control-Allow-Credentials": "true", "Cross-Origin-Resource-Policy": "cross-origin"}
        self.b.post("Fetch.fulfillRequest", {
            "requestId": p["requestId"], "responseCode": 200, "body": _PIXEL,
            "responseHeaders": [{"name": name, "value": value} for name, value in headers.items()]})

    def _stay(self, p: dict, url: str, why: str) -> None:
        """The browser does not go there: what it shows, stays."""
        self.moving = False
        self._fail(p, "Aborted")
        if self.out.pages:
            self.out.notes.append(f"it leads on to {url}, where the browser did not go: {why}")
        else:
            self.why = why

    def _answered(self, p: dict, url: str) -> None:
        """The answer to a request for a page, before any of it is read."""
        status = p.get("responseStatusCode", 0)
        headers = [(h["name"], h.get("value", "")) for h in p.get("responseHeaders") or ()]
        says = {k.lower(): v for k, v in headers}
        if status in (301, 302, 303, 307, 308) and says.get("location"):
            return self._go_on(p)                   # the next address is asked for like any other
        kind = says.get("content-type", "").partition(";")[0].strip().lower()
        why = f"network: {p.get('responseErrorReason', '')}"
        if status:
            self.gate.answered(url, status, headers)
            why = (f"HTTP {status}" if status >= 400 or status in (204, 205) else
                   f"content-type: {kind}" if kind and kind not in PAGE_TYPES else
                   "a download" if says.get("content-disposition", "").strip().lower().startswith("attachment") else "")
        if why:
            return self._stay(p, url, why)
        shown = self.next = Shown(url, status, headers)
        if self.asked == 1:
            return self._go_on(p)

        def body(got: dict) -> None:
            data = got.get("body", "")
            shown.body = base64.b64decode(data) if got.get("base64Encoded") else data.encode("utf-8")
            self._go_on(p)
        self.b.post("Fetch.getResponseBody", {"requestId": p["requestId"]}, then=body)

    # -- what happens in it -------------------------------------------------------------------
    def _opened(self, p: dict) -> None:
        frame = p["frame"]
        if frame["id"] != self.target:
            return
        if frame.get("unreachableUrl"):             # the browser shows a page of its own now
            raise CDPError(f"the page could not be opened: {frame['unreachableUrl'][:200]}")
        if self.next is not None:
            self.out.pages.append(self.next)
        self.next, self.moving, self.loaded = None, False, False
        self.waiting.clear()
        if not self.live:
            self.policy = "pauseIfNetworkFetchesPending"
            self.give_time(self.wait_ms)

    def _loaded(self, p: dict) -> None:
        self.loaded = True

    def _stopped(self, p: dict) -> None:
        if p.get("frameId") == self.target:         # also when the page has thought better of going elsewhere
            self.moving, self.loaded = False, True

    def _ended(self, p: dict) -> None:
        self.waiting.pop(p.get("requestId"), None)

    def give_time(self, ms: int) -> None:
        """So much of its time is to pass."""
        self.step, self.step_ms, self.done, self.drawing = 0, max(1, ms // STEPS), False, None
        self._pass()

    def _pass(self) -> None:
        self.before = self.events
        self.b.post("Emulation.setVirtualTimePolicy", {"policy": self.policy, "budget": self.step_ms,
                                                       "maxVirtualTimeTaskStarvationCount": 9999}, self.session)

    def _expired(self, p: dict) -> None:
        """A step has passed, and the clock stands. In a world of its own, where the page cannot say what a
        frame is, one is waited for."""
        self.step += 1
        since = self.drawing = time.monotonic()

        def draw(world: dict) -> None:
            self.b.post("Runtime.evaluate", {"expression": "new Promise(done => requestAnimationFrame(() => done(0)))",
                                             "awaitPromise": True, "contextId": world.get("executionContextId", 0)},
                        self.session, then=lambda _: self._drawn(since))
        self.b.post("Page.createIsolatedWorld", {"frameId": self.target}, self.session, then=draw)

    def _drawn(self, since: float) -> None:
        if since != self.drawing:
            return                                  # too late: the page went on without, or it is another one now
        self.drawing = None
        if self.step >= STEPS and (self.events == self.before or self.step >= 3 * STEPS):
            self.done = True                        # unless it still finds something to load
            return
        if self.step == STEPS // 2:                 # the first frames show it as a person finds it, the others all of it
            self._tall(TALL)
        self._pass()

    def _news(self):
        return ("rest" if (self.loaded if self.live else self.done) and not self.moving else
                "no frame" if self.drawing and time.monotonic() > self.drawing + FRAME_SECS else None)

    def _dialog(self, p: dict) -> None:
        """A page stands still until its alert is answered. Nothing is ever confirmed."""
        self.b.post("Page.handleJavaScriptDialog", {"accept": p.get("type") == "beforeunload"}, self.session)

    def _crashed(self, p: dict) -> None:
        raise CDPError("the page crashed the browser's tab")

    def _socket(self, p: dict) -> None:
        url = p.get("url", "")
        why = self.gate.part(url)
        if why:
            self.out.refuse(url, why)
        else:
            self.proxy.expect(url)

    # -- the work -----------------------------------------------------------------------------
    def left(self) -> float:
        return max(0.0, self.b.deadline - RESERVE_SECS - time.monotonic())

    def open(self, url: str) -> None:
        nav = self._do("Page.navigate", {"url": url})
        if nav.get("errorText") or not self.b.wait(lambda: self.out.pages or None, RESERVE_SECS):
            raise RenderError(f"navigation failed: {self.why or nav.get('errorText') or 'no page came'}")

    def _rest(self) -> bool:
        """Wait until it is at rest. False: it is not, but nothing happens any more, or the time is over."""
        while True:
            patience = self.left() if self.moving else min(self.left(), STUCK_SECS + self.b.heard - time.monotonic())
            news = self.b.wait(self._news, max(0, patience))
            if news == "no frame":
                self._drawn(self.drawing)
            elif news:
                return True
            elif not self.left() or not self.moving and STUCK_SECS + self.b.heard <= time.monotonic():
                return False

    def settle(self) -> None:
        """Until the page has done what it does by itself."""
        helped, note = 0, self.out.notes.append
        while self.live:
            if not self._rest():
                note("the page it leads on to did not come in time" if self.moving else
                     "something it loads had not ended and was not waited for any longer")
            asked = self.asked
            self.b.pause(min(self.wait_ms / 1000, self.left()))
            if asked == self.asked:                 # else it went on to another page, which needs its time too
                return self._wake()
        while not self._rest():
            if self.moving:
                return note("the page it leads on to did not come in time")
            helped += 1
            if helped > 2 or not self.left():
                return self._wake(0)
            if not self._wake(2.0):
                return
            if helped == 1:                         # its clock waits for something that does not end, a long poll for example
                note(f"something it loads had not ended after {STUCK_SECS:.0f} s and was broken off")
                self.endless.update(url for url in self.waiting.values() if url)
                self.b.post("Page.stopLoading", session=self.session)
            else:
                self.policy = "advance"
                self._pass()

    def _wake(self, secs: float = STUCK_SECS) -> bool:
        """True when it answers within secs. Else a script runs on and on, and is stopped: nothing could be read."""
        said = []
        self.b.post("Runtime.evaluate", {"expression": "0"}, self.session, then=said.append)
        if not self.b.wait(lambda: said or None, max(0, min(secs, self.b.deadline - RESERVE_SECS / 2 - time.monotonic()))):
            self.b.post("Runtime.terminateExecution", session=self.session)
            self.out.notes.append("its scripts did not come to an end and were stopped")
        return bool(said)

    def ask(self, expression: str):
        """evaluate(), also while the page is being exchanged for another one."""
        for last in (*(False,) * 20, True):
            try:
                return self.b.evaluate(self.session, expression)
            except CDPError as e:
                if last or "script error" in str(e):
                    raise
                self.b.pause(0.1)

    def wait_for(self, selector: str) -> None:
        while not self.ask(f"!!document.querySelector({json.dumps(selector)})"):
            if not self.left():
                self.out.notes.append(f"waitForSelector {selector!r} not found")
                return
            self.b.pause(0.2)

    def act(self, action: dict) -> None:
        (kind, arg), = action.items()
        if kind == "click":
            asked = self.asked
            if not self.ask(f"(() => {{ const e = document.querySelector({json.dumps(arg)}); "
                            "if (!e) return false; e.click(); return true; })()"):
                self.out.notes.append(f"click {arg!r}: no such element")
            self.b.pause(0.1)
            if self.asked != asked:                 # it was a link
                self.settle()
        elif kind == "scroll":
            to = "document.documentElement.scrollHeight" if arg == "bottom" else str(int(arg))
            self.ask(f"window.scrollTo(0, {to}); true")
        elif kind == "wait":
            self.b.pause(min(arg / 1000, self.left()))
        elif kind == "waitForSelector":
            self.wait_for(arg)

    def dom(self, max_bytes: int) -> str:
        """The page as HTML. No script of the page has a say in it, as it would in what outerHTML returns."""
        self._wake()
        for last in (*(False,) * 20, True):
            try:
                root = self._do("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
                html = self._do("DOM.getOuterHTML", {"nodeId": root})["outerHTML"]
                break
            except CDPError as e:
                if last or "DOM." not in str(e):
                    raise
                self.b.pause(0.1)                   # the page was just exchanged for another one
        if not html.strip():
            raise RenderError("browser returned an empty document")
        if len(html.encode("utf-8", "replace")) > max_bytes:
            raise RenderError(f"rendered page exceeds {max_bytes} bytes")
        return html

    def look_through(self) -> None:
        """Scroll down and up again, so that a picture of all of it has the images that are loaded on sight."""
        y = 0
        while y < MAX_SHOT_HEIGHT and self.left():
            height = self.ask(f"scrollTo(0, {y}); document.documentElement.scrollHeight")
            self.b.pause(0.05)
            y += VIEWPORT[1]
            if not isinstance(height, (int, float)) or y >= height:
                break
        self.ask("scrollTo(0, 0)")
        self.b.wait(lambda: None if self.waiting else True, min(3.0, self.left()))
        self.b.pause(0.1)

    def picture(self, extent: str, image_format: str) -> bytes:
        params = {"format": image_format, "captureBeyondViewport": extent == "fullPage"}
        if image_format == "jpeg":
            params["quality"] = 80
        if extent == "fullPage":
            m = self._do("Page.getLayoutMetrics")
            css = m.get("cssContentSize") or m.get("contentSize") or {}
            height = min(int(css.get("height") or VIEWPORT[1]), MAX_SHOT_HEIGHT)
            params["clip"] = {"x": 0, "y": 0, "width": VIEWPORT[0], "height": max(1, height), "scale": 1}
        return base64.b64decode(self._do("Page.captureScreenshot", params)["data"])

    def paper(self) -> bytes:
        return base64.b64decode(self._do("Page.printToPDF", {"printBackground": True})["data"])


def render_page(url: str, *, gate: Gate = None, allow_loopback: bool = False, wait_ms: int = 3000, timeout: float = 60,
                max_bytes: int = 5 * 1024 * 1024, wait_for: str = None, actions=None,
                screenshot: str = None, image_format: str = "png", pdf: bool = False,
                accept_language: str = "", allow_hosts=None, check=None, on_bytes=None, enough=None) -> RenderResult:
    """Open a page, let its scripts work for wait_ms after it came, and read its DOM. With `wait_for` (a CSS
    selector), `actions`, a `screenshot` ("viewport" or "fullPage") or a `pdf` it lives in real time.
    enough(html): without those, False gives the page three times as long once more.

    Raises RenderError when no browser is installed, the page cannot be opened, takes longer than timeout or is
    larger than max_bytes. gate: see Gate. What the gate raises ends the render, and so does what check raises,
    which is called while the browser works. allow_hosts: the browser connects only to these hosts and their
    subdomains. on_bytes(n): told of the bytes as they come; False ends the loading."""
    parts = split(url)
    if unusable(url):
        raise RenderError("only http(s) URLs can be rendered")
    errors = validate_actions(actions)
    if wait_for is not None and (not isinstance(wait_for, str) or len(wait_for) > MAX_SELECTOR):
        errors.append("waitForSelector: expected a CSS selector")
    if screenshot not in (None, "viewport", "fullPage") or image_format not in ("png", "jpeg"):
        errors.append("screenshot: expected viewport or fullPage, png or jpeg")
    if errors:
        raise RenderError("; ".join(errors))
    path = find_browser()
    if path is None:
        raise RenderError("no Chrome or Chromium found (set WW_SCRAPER_CHROME)")
    extra = shlex.split(os.environ.get("WW_SCRAPER_CHROME_ARGS", ""))
    port = parts.port or (443 if parts.scheme == "https" else 80)
    pictures = bool(screenshot or pdf)
    live = bool(wait_for or actions or pictures)
    most = MAX_MESSAGE if pictures else min(MAX_MESSAGE, 8 * max_bytes + (1 << 20))     # a letter can take 6 bytes
    for again in (True, False):
        out, visit = RenderResult(), None
        with tempfile.TemporaryDirectory(prefix="ww-scraper-chrome-", ignore_cleanup_errors=True) as profile, \
                FilteringProxy(allow_loopback, loopback_port=port, allow_hosts=allow_hosts, on_bytes=on_bytes,
                               announced=True) as proxy:
            try:
                with PipeBrowser([path, *_flags(profile, proxy.port, accept_language, extra), "about:blank"],
                                 time.monotonic() + timeout, check, most) as browser:
                    visit = _Visit(browser, gate or Gate(), proxy, out, wait_ms, live, pictures)
                    visit.open(url)
                    visit.settle()
                    if wait_for:
                        visit.wait_for(wait_for)
                    for action in actions or ():
                        visit.act(action)
                    out.html = visit.dom(max_bytes)
                    if enough is not None and not live and not enough(out.html):
                        out.longer = True
                        visit.give_time(3 * max(1000, int(wait_ms)))
                        visit.settle()
                        out.html = visit.dom(max_bytes)
                    if pdf or screenshot == "fullPage":
                        visit.look_through()
                    if screenshot:
                        out.screenshot = visit.picture(screenshot, image_format)
                    if pdf:
                        out.pdf = visit.paper()
            except CDPError as e:
                # Chrome sometimes dies during start-up on a busy machine: one more try, with a fresh profile
                if again and visit is None:
                    continue
                raise RenderError(str(e)) from None
        if proxy.full:
            out.notes.append("a part of what it loads is missing: the limit of bytes was reached")
        out.hosts, out.denied = sorted(set(proxy.allowed)), [d for d in proxy.denied if d["reason"] != UNASKED]
        return out


# --- "render": "auto" --------------------------------------------------------------------

_SHELL_IDS = re.compile(r"<div[^<>]{0,400}\sid=[\"']?(root|app|__next|__nuxt|svelte|main-app)(?=[\"'\s>])"
                        r"[^<>]{0,400}>\s{0,400}</div>", re.I)
_NOSCRIPT_JS = re.compile(r"<noscript[^<>]{0,400}>[^<]{0,300}(enable|turn on|włącz)[^<]{0,40}javascript", re.I)
_TAG = re.compile(r"<[^<>]*>")
_UNSEEN = re.compile(r"<(script|style|template|noscript)\b", re.I)


def visible_words(html: str) -> int:
    """Rough count of words a reader sees (scripts, styles and tags removed). One pass over the
    tags: a pattern that looks for the end of each script reads a hostile page once per tag."""
    count, pos, inside = 0, 0, ""
    for m in _TAG.finditer(html or ""):
        if inside:
            if m.group()[:len(inside) + 2].lower() == "</" + inside:
                pos, inside = m.end(), ""
            continue
        count += len(html[pos:m.start()].split())
        pos, begins = m.end(), _UNSEEN.match(m.group())
        inside = begins.group(1).lower() if begins else ""
    return count + (0 if inside else len((html or "")[pos:].split()))


def needs_render(html: str) -> bool:
    """True when raw HTML looks built by scripts: an empty app root, a noscript notice
    asking for JavaScript, or almost no text next to scripts."""
    if not html:
        return False
    if _SHELL_IDS.search(html) or _NOSCRIPT_JS.search(html):
        return True
    scripts = html.lower().count("<script")
    return scripts > 0 and visible_words(html) < 40
