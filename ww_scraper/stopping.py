"""Work that takes long can be broken off.

What a page holds decides how long it takes to read it, and a run can be told to stop meanwhile: its time is up, or
somebody cancelled it. Whoever works through the parts of a page calls pause() now and then. Once the run of this
thread is to stop, RunAborted is raised there.
"""
from __future__ import annotations

import contextlib
import threading

_HERE = threading.local()


@contextlib.contextmanager
def stoppable(check):
    """While this lasts, pause() calls check() in this thread."""
    before = getattr(_HERE, "check", None)
    _HERE.check = check
    try:
        yield
    finally:
        _HERE.check = before


def pause() -> None:
    check = getattr(_HERE, "check", None)
    if check is not None:
        check()
