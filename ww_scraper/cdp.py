"""A small Chrome DevTools Protocol client over --remote-debugging-pipe (stdlib only).

Chrome reads commands on file descriptor 3 and writes replies and events on descriptor 4,
each message a JSON object ended by a NUL byte. Nothing listens on a port. A tiny helper
process moves the two pipe ends to descriptors 3 and 4 before it becomes Chrome, so no
code runs between fork and exec in this (threaded) process.

Only what rendering needs is here: send a command, answer what the browser asks, wait for
something to happen. Every wait has a deadline.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

from . import ending

MAX_MESSAGE = 96 * 1024 * 1024       # a full-page screenshot in base64 stays well below this
MAX_DUE = 20_000                     # events that wait for their handler: a page that causes more is given up

# moves the inherited pipe ends to 3 and 4 (via descriptors >= 100, so neither clobbers the
# other), closes the originals and becomes the browser
_EXEC_HELPER = (
    "import fcntl,os,sys\n"
    "r,w=int(sys.argv[1]),int(sys.argv[2])\n"
    "a=fcntl.fcntl(r,fcntl.F_DUPFD,100);b=fcntl.fcntl(w,fcntl.F_DUPFD,100)\n"
    "os.close(r);os.close(w)\n"
    "os.dup2(a,3);os.dup2(b,4);os.close(a);os.close(b)\n"
    "os.execv(sys.argv[3],sys.argv[3:])\n"
)


class CDPError(RuntimeError):
    pass


class PipeBrowser:
    """A browser process driven over the DevTools pipe. Use as a context manager. check: called
    while it waits; what it raises ends the wait. One thread at a time may use it.

    Handlers (see on) run in the thread that waits. The time they take is ours, not the browser's:
    it moves the deadline and the end of every wait. heard: when the browser was last heard of."""

    def __init__(self, argv: list, deadline: float, check=None, most: int = MAX_MESSAGE):
        self.deadline, self._check, self._most = deadline, check, most
        cmd_r, self._cmd_w = os.pipe()            # we write commands, Chrome reads fd 3
        self._evt_r, evt_w = os.pipe()            # Chrome writes fd 4, we read
        try:
            self.proc = ending.start(
                [sys.executable, "-I", "-c", _EXEC_HELPER, str(cmd_r), str(evt_w), argv[0],
                 *argv[1:], "--remote-debugging-pipe"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                pass_fds=(cmd_r, evt_w))
        except OSError as e:
            for fd in (cmd_r, evt_w, self._cmd_w, self._evt_r):
                os.close(fd)
            raise CDPError(f"cannot start the browser: {e}") from None
        os.close(cmd_r)
        os.close(evt_w)
        self._next = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition()
        self._replies: dict = {}
        self._posted: dict = {}                 # id -> what to do with its result, or None
        self._handlers: dict = {}
        self._due: list = []                    # (handler, what it is given), until somebody waits
        self._closed = False
        self._error = None
        self.heard = time.monotonic()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    # -- plumbing ---------------------------------------------------------------------------
    def _read(self):
        buf, seen = bytearray(), 0              # of buf, the first `seen` bytes hold no end of a message
        try:
            while True:
                chunk = os.read(self._evt_r, 1 << 20)
                if not chunk:
                    break
                buf += chunk
                while (end := buf.find(b"\0", seen)) >= 0:
                    raw = bytes(buf[:end])
                    del buf[:end + 1]
                    seen = 0
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    self._take(msg)
                seen = len(buf)
                if seen > self._most:
                    self._error = "a DevTools message was too large"
                if self._error:
                    break
        except OSError as e:
            self._error = f"pipe: {e}"
        finally:
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def _take(self, msg: dict) -> None:
        with self._cond:
            mid = msg.get("id")
            if mid in self._posted:
                then = self._posted.pop(mid)
                if then is not None:
                    self._due.append((then, msg.get("result") or {}))
            elif mid is not None:
                self._replies[mid] = msg
            elif msg.get("method") in self._handlers:
                self._due.append((self._handlers[msg["method"]], msg.get("params") or {}))
            if len(self._due) > MAX_DUE:
                self._error = "the page asks for too much at once"
            self._cond.notify_all()

    def on(self, method: str, handler) -> None:
        """Call handler(params) for each such event, while somebody waits for the browser. A handler
        answers with post(), never with send()."""
        self._handlers[method] = handler

    def wait(self, found, secs: float = None):
        """What found() gives as soon as it gives something else than None. None when secs are over,
        or the deadline is there."""
        until = self.deadline if secs is None else min(self.deadline, time.monotonic() + secs)
        while True:
            with self._cond:
                if self._error:
                    raise CDPError(self._error)
                if not self._due:
                    if (got := found()) is not None:
                        return got
                    if self._closed:
                        raise CDPError("browser exited")
                    left = until - time.monotonic()
                    if left <= 0:
                        return None
                    self._cond.wait(min(left, 0.2))
                due, self._due = self._due, []
            if self._check is not None:
                self._check()
            if not due:
                continue
            began = time.monotonic()
            for handler, given in due:
                handler(given)
            self.heard = time.monotonic()
            self.deadline += self.heard - began
            until += self.heard - began

    def _write(self, method: str, params: dict, session: str, then=None, dropped: bool = False) -> int:
        with self._lock:
            self._next += 1
            mid = self._next
            if dropped:
                self._posted[mid] = then
            msg = {"id": mid, "method": method, "params": params or {}}
            if session:
                msg["sessionId"] = session
            data = json.dumps(msg).encode("utf-8") + b"\0"
            try:
                while data:
                    n = os.write(self._cmd_w, data)
                    data = data[n:]
            except OSError as e:
                raise CDPError(f"browser closed the pipe: {e}") from None
        return mid

    def post(self, method: str, params: dict = None, session: str = None, then=None) -> None:
        """Send a command and go on. then(result) is called like a handler, with {} when it failed."""
        self._write(method, params, session, then, dropped=True)

    def send(self, method: str, params: dict = None, session: str = None) -> dict:
        """The result of a command."""
        mid = self._write(method, params, session)
        reply = self.wait(lambda: self._replies.pop(mid, None))
        if reply is None:
            raise CDPError(f"no answer to {method} before the deadline")
        if "error" in reply:
            raise CDPError(f"{method}: {reply['error'].get('message', reply['error'])}")
        return reply.get("result") or {}

    def pause(self, seconds: float) -> None:
        """Let the page work."""
        self.wait(lambda: None, seconds)

    def evaluate(self, session: str, expression: str):
        """Value of a JavaScript expression in the page (awaited when it is a promise)."""
        res = self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                             "awaitPromise": True}, session)
        if res.get("exceptionDetails"):
            text = res["exceptionDetails"].get("exception", {}).get("description") or res["exceptionDetails"].get("text")
            raise CDPError(f"script error: {str(text)[:200]}")
        return (res.get("result") or {}).get("value")

    def close(self):
        self._check, self._handlers, self._due = None, {}, []
        if self.proc.poll() is None:
            self.deadline = time.monotonic() + 5
            try:
                self.send("Browser.close")
            except CDPError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._reader.join(2)                    # the process is gone, so it comes to the end
        for fd in (self._cmd_w, self._evt_r):
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
