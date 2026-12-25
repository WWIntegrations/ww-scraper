"""A server that sends exactly the bytes a test gives it, as slowly as the test wants."""
import contextlib
import socket
import threading
import time


PAGE = b"<title>A page</title><main><p>Some text of the page.</p></main>"


def answer(status=200, body=PAGE, ctype="text/html", **headers) -> bytes:
    """A whole HTTP answer. headers: Content_Length="5000" replaces the true one, None leaves it out."""
    head = {"Content-Type": ctype, "Content-Length": len(body), "Connection": "close",
            **{k.replace("_", "-"): v for k, v in headers.items()}}
    lines = [f"HTTP/1.1 {status} So"] + [f"{k}: {v}" for k, v in head.items() if v is not None]
    return "\r\n".join(lines).encode("latin-1") + b"\r\n\r\n" + body


class RawSite:
    """answers: request target -> bytes, or a function that gets this site and the socket. None stands for
    every other target, which gets a page otherwise; robots.txt is a 404. asked: the targets as they came;
    said: the whole requests, with the time of each. target: for such a function, what it answers."""

    def __init__(self, answers=None):
        self.answers = {"/robots.txt": answer(404, b""), **(answers or {})}
        self.asked, self.said, self.sent = [], [], 0
        self._over = threading.Event()
        self._now = threading.local()
        self._listeners = []
        self.base = f"http://127.0.0.1:{self._listen('127.0.0.1')}"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._over.set()
        for listener in self._listeners:
            listener.close()

    def elsewhere(self) -> str:
        """The same server under another address: another site to everybody who asks. OSError without IPv6."""
        return f"http://[::1]:{self._listen('::1', int(self.base.rpartition(':')[2]))}"

    def _listen(self, host, port=0) -> int:
        listener = socket.create_server((host, port), family=socket.AF_INET6 if ":" in host else socket.AF_INET)
        self._listeners.append(listener)
        threading.Thread(target=self._serve, args=(listener,), daemon=True).start()
        return listener.getsockname()[1]

    def _serve(self, listener):
        with contextlib.suppress(OSError):
            while True:
                conn, _ = listener.accept()
                threading.Thread(target=self._answer, args=(conn,), daemon=True).start()

    def _answer(self, conn):
        with conn, contextlib.suppress(OSError, IndexError):
            request = conn.recv(65536)
            target = request.split(b" ")[1].decode("latin-1")
            self.said.append((time.monotonic(), request))
            self.asked.append(target)
            self._now.target = target
            what = self.answers.get(target) or self.answers.get(None) or answer()
            if callable(what):
                what(self, conn)
            else:
                conn.sendall(what)

    @property
    def target(self) -> str:
        return self._now.target

    def pages(self) -> list:
        """What was asked for besides robots.txt."""
        return [t for t in self.asked if t != "/robots.txt"]

    def drip(self, conn, chunk: bytes, every: float = 0.05) -> None:
        """Send chunk again and again, until the other side has had enough."""
        while not self._over.wait(every):
            conn.sendall(chunk)
            self.sent += len(chunk)


class KeptAlive(RawSite):
    """Answers request after request on one connection, as most servers do. answers: request target -> the
    answers to it, one after the other; the last one again and again; every other target gets a 404.
    connections: how many were opened."""

    connections = 0

    def _answer(self, conn):
        self.connections += 1
        with conn, contextlib.suppress(OSError, IndexError):
            while request := conn.recv(65536):
                target = request.split(b" ")[1].decode("latin-1")
                left = self.answers.get(target) or [answer(404, b"", Connection="keep-alive")]
                nth = self.asked.count(target)
                self.asked.append(target)
                what = left[min(nth, len(left) - 1)]
                if callable(what):
                    what(self, conn)
                else:
                    conn.sendall(what)
