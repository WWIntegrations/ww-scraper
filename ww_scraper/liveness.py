"""Is anything still working on a run that is not finished?

Every run holds a lock on runs/<id>.lock for as long as it goes on. The system lets go of the lock
when the process ends, however it ends: a closed terminal, a crash, a power cut. So a record that is
not finished and whose lock is free belongs to a process that is gone. The next one who reads it
settles it as ABORTED: what the run had collected stays, and resuming goes on from there. The same
lock keeps two processes from working on one run.

A run without a lock file was started by a version before 2.0, or lies on a disk without locks. It is
settled only when nothing of it has changed for a day.
"""
from __future__ import annotations

import contextlib
import datetime
import os
import threading
import time

try:
    import fcntl
except ImportError:         # Windows: records stay as they were written
    fcntl = None

PATIENCE = 1.0              # seconds; whoever settles a record has its lock for a moment
SILENT_SECS = 86400.0
GONE = "the process that ran it ended before the run did; what it collected is kept, resume it to go on"

_HELD: dict = {}            # lock file -> the open file (None where there are no locks), for the runs of this process
_LOCK = threading.Lock()
_ALONE = threading.RLock()


def _key(storage, run_id) -> str:
    folder, name = os.path.split(storage.lock_path(run_id))
    return os.path.join(os.path.realpath(folder), name)         # of the file itself: a link is not a lock of its target


def _take(path, mode):
    """The open file with its lock, or None when another one has it. OSError when there is no file
    to open, or no locks on this disk."""
    while True:
        handle = open(path, mode)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.path.samestat(os.fstat(handle.fileno()), os.stat(path)):
                return handle
        except BlockingIOError:
            handle.close()
            return None
        except FileNotFoundError:
            pass                    # its holder has just removed it: this was the lock of nothing
        except BaseException:
            handle.close()
            raise
        handle.close()


def hold(storage, run_id, *, anew: bool = False) -> bool:
    """Take the lock of a run for this process, until release() or the end of the process. False
    when another process works on the run; with anew also when this one does already."""
    key, end = _key(storage, run_id), time.monotonic() + PATIENCE
    while True:
        with _LOCK:
            if key in _HELD:
                return not anew
            try:
                if fcntl is None:
                    raise OSError("no locks on this system")
                os.makedirs(os.path.dirname(key), exist_ok=True)
                handle = _take(key, "a+b")
            except OSError:
                _HELD[key] = None   # the run goes on without a lock: only this process knows of it
                return True
            if handle is not None:
                _HELD[key] = handle
                return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)


def held(storage, run_id) -> bool:
    """Does this process work on the run?"""
    return _key(storage, run_id) in _HELD


@contextlib.contextmanager
def alone(folder):
    """Nobody else who asks for it is in this folder meanwhile, in this process or another."""
    os.makedirs(folder, exist_ok=True)
    with _ALONE, open(os.path.join(folder, ".lock"), "a+b") as handle:
        if fcntl is not None:
            with contextlib.suppress(OSError):          # a disk without locks
                fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def release(storage, run_id) -> None:
    """Let go of a run. The lock file goes too, unless the end of the run could not be written."""
    key = _key(storage, run_id)
    with _LOCK:
        handle = _HELD.pop(key, None)
    if handle is None:
        return
    try:
        if _finished(storage.read_run(run_id)):
            os.unlink(key)
    except (OSError, ValueError):
        pass
    finally:
        handle.close()


def settle(storage, rec: dict) -> dict:
    """The record of a run, brought to its end when the process that worked on it is gone."""
    if _finished(rec) or fcntl is None:
        return rec
    run_id = rec["id"]
    key = _key(storage, run_id)
    if key in _HELD:
        return rec
    try:
        handle = _take(key, "r+b")
    except FileNotFoundError:       # finished a moment ago, or started without a lock
        rec = storage.read_run(run_id) or rec
        if not _finished(rec) and time.time() - _last_change(storage, run_id) > SILENT_SECS:
            _end(storage, rec)
        return rec
    except OSError:
        return rec
    if handle is None:
        return rec
    try:
        rec = storage.read_run(run_id) or rec       # it may have ended just before its lock came free
        if not _finished(rec):
            _end(storage, rec)
        os.unlink(key)
    except (OSError, ValueError):
        pass
    finally:
        handle.close()
    return rec


def _finished(rec) -> bool:
    from .actor import TERMINAL
    return rec is None or rec.get("status") in TERMINAL


def _last_change(storage, run_id) -> float:
    last = 0.0
    for path in storage.run_paths(run_id):
        for p in (path, *(path.rglob("*") if path.is_dir() else ())):
            try:
                last = max(last, p.stat().st_mtime)
            except OSError:
                continue
    return last


def _end(storage, rec: dict) -> None:
    when = datetime.datetime.fromtimestamp(_last_change(storage, rec["id"]), datetime.timezone.utc)
    rec.update(status="ABORTED", statusMessage=GONE,
               finishedAt=when.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
               itemCount=storage.dataset(rec.get("defaultDatasetId") or rec["id"]).count())
    try:
        storage.save_run(rec)
    except OSError:
        pass                        # a storage that can only be read: right for this reader at least
