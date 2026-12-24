"""How this process ends when it is told to: Ctrl+C, SIGTERM (systemd, docker, timeout), a closed
terminal. Its runs stop as an abort stops them: what they have is stored, and they can be resumed.
The browsers it has started end with it."""
from __future__ import annotations

import contextlib
import os
import queue
import signal
import subprocess
import sys
import threading
import weakref

_STARTED: weakref.WeakSet = weakref.WeakSet()
_LOCK = threading.Lock()
_closing = False


def start(cmd: list, **how) -> subprocess.Popen:
    """subprocess.Popen(), remembered. Raises OSError, also once end_all() was called."""
    with _LOCK:
        if _closing:
            raise OSError("this process is ending")
        proc = subprocess.Popen(cmd, **how)
        _STARTED.add(proc)
    return proc


def end_all() -> None:
    """Kill all that start() has started, and let no new one start. For a process that is about to end."""
    global _closing
    with _LOCK:
        _closing = True
        started = list(_STARTED)
    for proc in started:
        with contextlib.suppress(OSError):
            proc.kill()                         # nothing happens when it has ended already


def leave(code: int = 0) -> int:
    """The exit code. When threads still wait for some website, the process ends here, without them."""
    if threading.active_count() > 1:
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.flush()
        os._exit(code)
    return code


def on_signals(do) -> dict:
    """Call do(signal, frame) when this process is told to stop; returns what each signal did before.
    One that is ignored stays ignored: nohup and the background jobs of a shell rely on it."""
    told = [getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)]
    return {sig: signal.signal(sig, do) for sig in told if signal.getsignal(sig) is not signal.SIG_IGN}


def signals() -> queue.SimpleQueue:
    """From now on each signal that tells this process to stop is a number in this queue, and nothing else happens.

    A handler interrupts the main thread anywhere: where it holds a lock, and where Python drops whatever is raised
    (a destructor, the callback of a weak reference), so that the signal would be lost. So it takes no lock and
    raises nothing. It puts a word into a queue that is made for this, and a thread does the rest."""
    asked: queue.SimpleQueue = queue.SimpleQueue()
    on_signals(lambda sig, frame: asked.put(int(sig)))
    return asked


@contextlib.contextmanager
def graceful():
    """While this lasts, the first signal aborts the runs of this process and lets them end, and the
    second one ends the process at once. Python has signals in the main thread only; in another one
    nothing changes."""
    from .actor import abort_live, any_live
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    asked: queue.SimpleQueue = queue.SimpleQueue()          # as in signals()

    def work():
        if not asked.get():
            return
        while True:
            abort_live()                        # also a run that begins only now
            with contextlib.suppress(queue.Empty):
                again = asked.get(timeout=0.2)
                if again:
                    end_all()
                    os._exit(128 + again)
                return

    def told(sig, frame):
        asked.put(int(sig))
        if not any_live():
            raise KeyboardInterrupt             # nothing to store. When it is lost, work() stops the run that comes
        with contextlib.suppress(OSError):
            os.write(2, b"\nstopping; what is stored stays and can be resumed (once more: end at once)\n")

    threading.Thread(target=work, daemon=True).start()
    before = on_signals(told)
    try:
        yield
    finally:
        for sig, old in before.items():
            signal.signal(sig, signal.SIG_DFL if old is None else old)
        asked.put(0)
