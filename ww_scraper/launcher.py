"""Runs in the background of a server (HTTP API, MCP): how many go on at once, and how they stop."""
from __future__ import annotations

import contextlib
import threading
import time

from . import liveness
from .actor import _now, discard_secrets, execute_run, request_abort
from .storage import Storage


class Launcher:
    """Executes prepared runs in threads of this process, at most max_runs of them at once
    (0 = no cap). The others wait as READY."""

    def __init__(self, storage: Storage, *, max_runs: int = 0, allow_loopback: bool = False):
        self.storage = storage
        self.allow_loopback = allow_loopback
        self.runs: dict = {}                    # run id -> (its thread, the event that stops it)
        self.max_runs = max(0, int(max_runs or 0))
        self._slots = threading.Semaphore(self.max_runs) if self.max_runs else None

    def launch(self, rec: dict, webhooks=None, **run) -> dict:
        """Start a record made by prepare_run(). run: passed to execute_run()."""
        abort = threading.Event()
        t = threading.Thread(target=self._execute, args=(rec, abort, webhooks), kwargs=run, daemon=True)
        self.runs[rec["id"]] = (t, abort)
        t.start()
        return rec

    def _execute(self, rec, abort, webhooks, **run):
        run = {"allow_loopback": self.allow_loopback, "abort_event": abort, "webhooks": webhooks, **run}
        if self._slots is None:
            return execute_run(rec, self.storage, **run)
        if not self._slots.acquire(blocking=False):
            rec["statusMessage"] = f"waiting for a free run slot ({self.max_runs} running)"
            with contextlib.suppress(OSError):  # a full disk is told when the run starts
                self.storage.save_run(rec)
            while not self._slots.acquire(timeout=0.2):
                if abort.is_set():              # aborted while waiting: it never starts
                    discard_secrets(rec["id"])
                    rec.update(status="ABORTED", statusMessage="aborted before it started", finishedAt=_now())
                    with contextlib.suppress(OSError):
                        self.storage.save_run(rec)
                    liveness.release(self.storage, rec["id"])
                    if webhooks:
                        from .webhooks import dispatch
                        dispatch(rec, webhooks, allow_loopback=run["allow_loopback"])
                    return rec
        try:
            rec["statusMessage"] = ""
            return execute_run(rec, self.storage, **run)
        finally:
            self._slots.release()

    def working(self, run_id: str) -> bool:
        """Is a thread of this process still busy with the run?"""
        entry = self.runs.get(run_id)
        return entry is not None and entry[0].is_alive()

    def wait(self, run_id: str, secs: float) -> None:
        self.runs[run_id][0].join(max(0.0, secs))

    def ask_to_stop(self, run_id: str) -> bool:
        """False when the run was not started here."""
        entry = self.runs.get(run_id)
        if entry is None:
            return False
        if not request_abort(run_id):           # not started yet: the event stops it at once
            entry[1].set()
        return True

    def abort(self, run_id: str, secs: float = 10) -> bool:
        """Stop a run and wait until it has ended, at most secs. False when it was not started here."""
        if not self.ask_to_stop(run_id):
            return False
        self.wait(run_id, secs)
        return True

    def stop(self, secs: float) -> None:
        """Stop every run, and give all of them together secs to end."""
        end = time.monotonic() + secs
        busy = [run_id for run_id in list(self.runs) if self.working(run_id)]
        for run_id in busy:
            self.ask_to_stop(run_id)
        for run_id in busy:
            self.wait(run_id, end - time.monotonic())
