"""A browser for tests on a computer that has none. It opens pages through the proxy it is given, knows the few
statements that the scripts of these pages are made of, and tells of it in the words of the DevTools protocol, as
far as render.py listens. The tests in test_browser_rules.py run in it and in the real one, so the two agree."""
import base64
import collections
import http.client
import re
import time
from urllib.parse import urljoin, urlsplit

from ww_scraper import render


def shows(html, **more):
    """For tests that are not about the browser: a render.render_page that shows this of every page. more: other
    fields of the result."""
    def render_page(url, **kw):
        out = render.RenderResult()
        out.html = html
        out.pages.append(render.Shown(url, 200, []))
        for name, value in more.items():
            setattr(out, name, value)
        return out
    return render_page


STATEMENTS = [(re.compile(pattern), name) for pattern, name in (
    (r'location\.href = "(.*)"', "go"),
    (r"location\.reload\(\)", "reload"),
    (r'document\.body\.append\("(.*)"\)', "say"),
    (r'fetch\("(.*)"\)\.then\(r => r\.text\(\)\)\.then\(t => document\.body\.append\(t\)\)', "load"),
    (r"setTimeout\(\(\) => \{(.*)\}, (\d+)\)", "later"),
    (r'window\.print\(\)', "nothing"))]
_PART = re.compile(r"""<script\ src="(?P<Script>[^"]*)">           | <script>(?P<code>.*?)</script>
                     | <img\ src="(?P<Image>[^"]*)"                 | <iframe\ src="(?P<Frame>[^"]*)"
                     | <link\ rel="stylesheet"\ href="(?P<Stylesheet>[^"]*)"
                     | <meta\ http-equiv="refresh"\ content="(?P<secs>\d+);url=(?P<then>[^"]*)">""", re.S | re.X)


class Asked:
    """A request on its way. told: what to do with the text of the answer. answer: (status, headers, body) once it came."""

    def __init__(self, number, url, kind, told=None):
        self.id, self.url, self.kind, self.told, self.answer = number, url, kind, told, None

    @property
    def main(self) -> bool:
        return self.kind == "Document"


class FakeBrowser:
    """What cdp.PipeBrowser is for the renderer."""

    def __init__(self, argv, deadline, check=None, most=0):
        flags = dict(flag.partition("=")[::2] for flag in argv)
        self.port, self.agent = urlsplit(flags["--proxy-server"]).port, flags["--user-agent"]
        self.deadline, self.check, self.heard = deadline, check, time.monotonic()
        self.handlers, self.due, self.held, self.made = {}, collections.deque(), {}, 0
        self.url = self.served = ""
        self.said, self.timers, self.now, self.grant = [], [], 0, None
        self.live, self.finished, self.failed = True, True, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.held.clear()

    # -- as cdp.PipeBrowser ---------------------------------------------------------------------
    def on(self, method, handler):
        self.handlers[method] = handler

    def post(self, method, params=None, session=None, then=None):
        got = self.do(method, params or {})
        if then is not None:
            self.due.append((then, got))

    def send(self, method, params=None, session=None):
        if method == "Page.navigate":
            self.go(params["url"])
            self.wait(lambda: self.served or self.failed or None)
            return {"errorText": "net::ERR_ABORTED"} if self.failed else {}
        return self.do(method, params or {})

    def wait(self, found, secs=None):
        until = min(self.deadline, time.monotonic() + (1e9 if secs is None else secs))
        while True:
            if self.check is not None:
                self.check()
            if self.due:
                handler, given = self.due.popleft()
                handler(given)
                self.heard = time.monotonic()
            elif (got := found()) is not None:
                return got
            elif not self.work():
                if time.monotonic() >= until:
                    return None
                time.sleep(0.001)

    def pause(self, seconds):
        self.wait(lambda: None, min(seconds, 0.02))         # nothing here takes longer

    def evaluate(self, session, expression):
        wanted = re.search(r'querySelector\("#([\w-]+)"\)', expression)
        if wanted is None:
            return 800
        there = re.search(rf'<a id="{wanted[1]}" href="([^"]*)"', self.dom())
        if there and "click()" in expression:
            self.go(there[1])
        return there is not None

    # -- the page ---------------------------------------------------------------------------------
    def tell(self, method, **params):
        if method in self.handlers:
            self.due.append((self.handlers[method], params))

    def dom(self) -> str:
        return self.served.replace("</body>", "") + " ".join(self.said)

    def go(self, url):
        self.ask(url, "Document")

    def ask(self, url, kind, told=None):
        self.made += 1
        asked = Asked(f"r{self.made}", urljoin(self.url, url).partition("#")[0], kind, told)
        self.held[asked.id] = asked
        self.tell("Fetch.requestPaused", **self.about(asked))

    def about(self, asked) -> dict:
        return {"requestId": asked.id, "networkId": "n" + asked.id, "frameId": "main" if asked.main else "part",
                "resourceType": "Document" if asked.kind == "Frame" else asked.kind,
                "request": {"url": asked.url, "headers": {}}}

    def run(self, code):
        for line in filter(None, (line.strip() for line in code.splitlines())):
            for pattern, name in STATEMENTS:
                if known := pattern.fullmatch(line):
                    getattr(self, "do_" + name)(*known.groups())
                    break
            else:
                raise AssertionError(f"the fake browser does not know this statement: {line}")

    def do_go(self, url):
        self.go(url)

    def do_reload(self):
        self.go(self.url)

    def do_say(self, text):
        self.said.append(text)

    def do_load(self, url):
        self.ask(url, "Fetch", self.said.append)

    def do_later(self, code, ms):
        self.timers.append((self.now + int(ms), code))

    def do_nothing(self):
        pass

    def show(self, asked):
        """The page is on the screen from now on."""
        self.url, self.served = asked.url, asked.answer[2].decode()
        self.said, self.timers, self.now, self.finished = [], [], 0, False
        self.held = {}
        self.tell("Page.frameNavigated", frame={"id": "main", "url": asked.url})
        for part in _PART.finditer(self.served):
            if part["code"] is not None:
                self.run(part["code"])
            elif part["then"]:
                self.timers.append((1000 * int(part["secs"]), f'location.href = "{part["then"]}"'))
            else:
                self.ask(part[part.lastgroup], part.lastgroup, self.run if part.lastgroup == "Script" else None)

    def work(self) -> bool:
        """When nobody has anything to say, time passes. False: there is nothing left to do."""
        if self.held:
            return False
        if not self.finished:
            self.finished = True
            self.tell("Page.loadEventFired")
            self.tell("Page.frameStoppedLoading", frameId="main")
            return True
        until = float("inf") if self.live else self.grant
        if until is None:
            return False
        due = min((timer for timer in self.timers if timer[0] <= until), default=None)
        if due is not None:
            self.timers.remove(due)
            self.now = due[0]
            self.run(due[1])
            return True
        if self.live:
            return False
        self.now, self.grant = until, None
        self.tell("Emulation.virtualTimeBudgetExpired")
        return True

    # -- commands ---------------------------------------------------------------------------------
    def do(self, method, params) -> dict:
        act = getattr(self, method.replace(".", "_"), None)
        return (act(**params) if act else None) or {}

    def Target_createTarget(self, url):
        return {"targetId": "main"}

    def Target_attachToTarget(self, targetId, flatten):
        return {"sessionId": "session"}

    def Emulation_setVirtualTimePolicy(self, policy, budget, **more):
        self.live, self.grant = False, self.now + budget

    def DOM_getDocument(self, depth):
        return {"root": {"nodeId": 1}}

    def DOM_getOuterHTML(self, nodeId):
        return {"outerHTML": self.dom()}

    def Page_captureScreenshot(self, **params):
        return {"data": base64.b64encode(b"\x89PNG of " + self.url.encode()).decode()}

    def Page_printToPDF(self, **params):
        return {"data": base64.b64encode(b"%PDF- of " + self.url.encode()).decode()}

    def Page_getLayoutMetrics(self):
        return {"cssContentSize": {"height": 800}}

    def Fetch_fulfillRequest(self, requestId, **answer):
        self.held.pop(requestId, None)

    def Fetch_getResponseBody(self, requestId):
        return {"body": base64.b64encode(self.held[requestId].answer[2]).decode(), "base64Encoded": True}

    def Fetch_failRequest(self, requestId, errorReason):
        asked = self.held.pop(requestId, None)
        if asked is None or not asked.main:
            return
        self.failed = not self.served
        self.tell("Page.frameStoppedLoading", frameId="main")

    def Fetch_continueRequest(self, requestId):
        asked = self.held.get(requestId)
        if asked is None:                               # of a page that is not there any more
            return
        if asked.answer is None:
            try:
                asked.answer = self.fetch(asked)
            except (OSError, http.client.HTTPException):
                return self.broken(asked)
            if asked.main or asked.kind == "Frame":
                status, headers, _ = asked.answer
                return self.tell("Fetch.requestPaused", **self.about(asked), responseStatusCode=status,
                                 responseHeaders=[{"name": name, "value": value} for name, value in headers])
        del self.held[requestId]
        status, headers, body = asked.answer
        to = next((value for name, value in headers if name.lower() == "location"), "")
        if status in (301, 302, 303, 307, 308) and to:
            self.ask(urljoin(asked.url, to), asked.kind, asked.told)
        elif asked.main:
            self.show(asked)
        else:
            self.tell("Network.loadingFinished", requestId="n" + asked.id)
            if asked.told is not None and status == 200:
                asked.told(body.decode())

    def broken(self, asked):
        if asked.main:
            return self.tell("Fetch.requestPaused", **self.about(asked), responseErrorReason="ConnectionClosed")
        del self.held[asked.id]
        self.tell("Network.loadingFailed", requestId="n" + asked.id)

    def fetch(self, asked) -> tuple:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest("GET", asked.url, skip_host=True, skip_accept_encoding=True)
            for name, value in (("Host", urlsplit(asked.url).netloc), ("User-Agent", self.agent),
                                ("Sec-Fetch-Dest", {"Fetch": "empty"}.get(asked.kind, asked.kind.lower()))):
                conn.putheader(name, value)
            conn.endheaders()
            got = conn.getresponse()
            return got.status, got.getheaders(), got.read()
        finally:
            conn.close()
