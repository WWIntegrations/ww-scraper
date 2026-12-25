"""cdp.py, the client that drives the browser over two pipes: small programs in the place of the browser, which
answer as it does, or not at all."""
import sys
import time

import pytest
from fake_browser import FakeBrowser
from raw_site import RawSite, answer

from ww_scraper import render
from ww_scraper.actor import RunAborted
from ww_scraper.cdp import CDPError, PipeBrowser
from ww_scraper.render import RenderError, render_page

# reads commands on descriptor 3 and writes on 4, as Chrome does; every test adds what it says to them
READS = """
import json, os, sys, time
def say(*messages):
    os.write(4, b"".join((m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\\0" for m in messages))
def commands():
    buf = b""
    while chunk := os.read(3, 65536):
        *whole, buf = (buf + chunk).split(b"\\0")
        yield from map(json.loads, whole)
"""
ANSWERS = """
for c in commands():
    say(b"this is no message", *c["params"].pop("events", ()), {"id": c["id"], "result": {"to": c["method"], **c["params"]}})
    if c["method"] == "Browser.close":
        break
"""


def program(code: str, secs: float = 10, **more) -> PipeBrowser:
    return PipeBrowser([sys.executable, "-I", "-c", READS + code], time.monotonic() + secs, **more)


def stop_after(secs: float):
    end = time.monotonic() + secs

    def check():
        if time.monotonic() > end:
            raise RunAborted("stopped")
    return check


def test_commands_and_answers():
    with program(ANSWERS) as b:
        assert b.send("Page.enable") == {"to": "Page.enable"}
        assert b.send("Page.navigate", {"url": "x" * 300_000})["url"] == "x" * 300_000      # more than a pipe holds
        got = []
        b.post("One", {"n": 1}, then=got.append)
        b.post("Two")                               # nobody is interested in the answer
        assert b.send("Three") == {"to": "Three"} and got == [{"to": "One", "n": 1}]
    assert b.proc.returncode == 0


def test_a_command_that_fails():
    with program("""
for c in commands():
    say({"id": c["id"], "error": {"code": -32000, "message": "No such page"}})
    if c["method"] == "Browser.close":
        break
""") as b:
        with pytest.raises(CDPError, match="Page.navigate: No such page"):
            b.send("Page.navigate")
        got = []
        b.post("Page.navigate", then=got.append)
        assert b.wait(lambda: got or None) == [{}]


def test_events_come_in_their_order_and_may_be_answered():
    with program(ANSWERS) as b:
        seen = []
        b.on("A", lambda p: (seen.append(p["n"]), b.post("Go", {"n": p["n"]}, then=lambda r: seen.append(-r["n"]))))
        b.on("B", lambda p: seen.append("b"))
        assert b.send("Say", {"events": [{"method": "A", "params": {"n": 1}}, {"method": "Nobody listens"}, {"method": "B"},
                                         {"method": "A", "params": {"n": 2}}]}) == {"to": "Say"}
        assert seen[:3] == [1, "b", 2]              # before the answer that came after them
        b.wait(lambda: len(seen) == 5 or None)
        assert seen[3:] == [-1, -2]


def test_the_time_of_a_handler_is_not_taken_from_the_browser():
    with program("""
time.sleep(0.3)
say({"method": "Slow"})
""" + ANSWERS, secs=1.5) as b:
        b.on("Slow", lambda p: time.sleep(1.5))
        assert b.wait(lambda: None, 0.6) is None and b.deadline - time.monotonic() > 0.4
        assert b.send("Page.enable")                # it would have been over long ago


@pytest.mark.parametrize("wait", [lambda b: b.send("Page.enable"), lambda b: b.wait(lambda: None), lambda b: b.pause(20)],
                         ids=["answer", "event", "pause"])
def test_a_stopped_run_does_not_wait_for_the_browser(wait):
    began = time.monotonic()
    b = program("time.sleep(20)", 20, check=stop_after(0.4))
    try:
        with pytest.raises(RunAborted):
            wait(b)
        assert time.monotonic() - began < 2
    finally:
        b.proc.kill()
        b.close()


def test_a_browser_that_says_nothing():
    b = program("time.sleep(20)", 0.4)
    try:
        with pytest.raises(CDPError, match="no answer to Page.enable before the deadline"):
            b.send("Page.enable")
    finally:
        b.proc.kill()
        b.close()


@pytest.mark.parametrize("code, why", [
    ("", "browser exited|closed the pipe"),
    ("os.write(4, b'x' * 3000); time.sleep(5)", "too large"),
    ("say(*({'method': 'A'} for _ in range(20500))); time.sleep(5)", "too much at once")])
def test_what_ends_it(code, why):
    b = program(code, most=2000)
    b.on("A", lambda p: None)
    b._reader.join(5)
    with pytest.raises(CDPError, match=why):
        b.send("Page.enable")
    b.proc.kill()
    b.close()


def test_a_program_that_cannot_be_started():
    with pytest.raises(CDPError, match="browser exited|closed the pipe"), \
            PipeBrowser(["/nonexistent/chrome"], time.monotonic() + 5) as b:
        b.send("Page.enable")


# --- a browser that dies ---------------------------------------------------------------------------

class Dying(FakeBrowser):
    """Exits as often as fails says: before it shows a page, or after."""
    fails, started, when = 1, 0, "Target.createTarget"

    def send(self, method, params=None, session=None):
        if method == self.when and Dying.started <= Dying.fails:
            raise CDPError("browser exited")
        return super().send(method, params, session)

    def __init__(self, *args):
        Dying.started += 1
        super().__init__(*args)


@pytest.mark.parametrize("fails, when, opened", [
    (1, "Target.createTarget", 1), (2, "Target.createTarget", 0), (1, "DOM.getDocument", 1)])
def test_a_browser_that_dies_before_it_opened_a_page_is_started_once_more(monkeypatch, fails, when, opened):
    monkeypatch.setattr(render, "PipeBrowser", Dying)
    monkeypatch.setattr(render, "find_browser", lambda: "a browser")
    monkeypatch.setattr(Dying, "fails", fails)
    monkeypatch.setattr(Dying, "started", 0)
    monkeypatch.setattr(Dying, "when", when)
    with RawSite({"/": answer(200, b"<p>Text</p>")}) as raw:
        if fails == 1 and when != "DOM.getDocument":
            assert "Text" in render_page(raw.base + "/", allow_loopback=True).html
        else:
            with pytest.raises(RenderError, match="browser exited"):
                render_page(raw.base + "/", allow_loopback=True)
        assert raw.asked == ["/"] * opened and Dying.started == (1 if when == "DOM.getDocument" else 2)
