"""Runs whose process is gone, and two processes that want the same run."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ww_scraper import liveness
from ww_scraper.actor import Actor, InputError, execute_run, prepare_run, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.storage import Storage, StorageError

ROOT = Path(__file__).resolve().parents[1]
CHILD = """
import sys, time
from ww_scraper.actor import Actor, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.storage import Storage

class Slow(Actor):
    name = "slow"
    input_schema = {"properties": {}}
    def run(self, ctx):
        ctx.push_data([{"n": 1}, {"n": 2}])
        print(ctx.run_id, flush=True)
        while True:
            time.sleep(0.05)
            ctx.check_abort()

ACTORS["slow"] = Slow()
run_actor("slow", {}, Storage(sys.argv[1]))
"""


class Counting(Actor):
    """Stores one more item each time it is started."""
    name = "slow"
    input_schema = {"properties": {}}

    def run(self, ctx):
        ctx.push_data({"n": ctx.dataset.count() + 1})


@pytest.fixture
def child(tmp_path, monkeypatch):
    monkeypatch.setitem(ACTORS, "slow", Counting())
    proc = subprocess.Popen([sys.executable, "-c", CHILD, str(tmp_path)], stdout=subprocess.PIPE, text=True,
                            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    run_id = proc.stdout.readline().strip()
    yield Storage(tmp_path), run_id, proc
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def test_a_run_whose_process_was_killed_is_settled_and_can_go_on(child):
    storage, run_id, proc = child
    assert storage.load_run(run_id)["status"] == "RUNNING"           # its process is alive
    proc.send_signal(signal.SIGKILL)
    proc.wait()
    rec = storage.load_run(run_id)
    assert (rec["status"], rec["itemCount"]) == ("ABORTED", 2) and "resume it" in rec["statusMessage"]
    assert rec["startedAt"] <= rec["finishedAt"]
    assert storage.read_run(run_id) == rec == storage.list_runs()[0]      # written, not only shown
    assert not storage.lock_path(run_id).exists() and not storage.run_is_live(run_id)
    again = run_actor("slow", None, storage, run_id=run_id)
    assert (again["status"], again["resumedFrom"], again["itemCount"]) == ("SUCCEEDED", "ABORTED", 3)
    assert not storage.lock_path(run_id).exists()


def test_one_run_is_never_worked_on_by_two_processes(child):
    storage, run_id, _ = child
    before = (storage.kv(run_id).get("INPUT"), storage.read_run(run_id))
    with pytest.raises(InputError, match="in another process"):
        prepare_run("slow", None, storage, run_id=run_id)
    with pytest.raises(InputError, match="in another process"):
        execute_run(dict(before[1]), storage)
    assert (storage.kv(run_id).get("INPUT"), storage.read_run(run_id)) == before
    with pytest.raises(StorageError, match="still going"):
        storage.delete_run(run_id)


def test_a_run_of_this_process_is_not_settled(storage, monkeypatch):
    seen = []

    class Looking(Actor):
        name = "looking"
        input_schema = {"properties": {}}

        def run(self, ctx):
            seen.append((ctx.storage.load_run(ctx.run_id)["status"], storage.lock_path(ctx.run_id).exists()))
    monkeypatch.setitem(ACTORS, "looking", Looking())
    rec = prepare_run("looking", {}, storage)
    assert storage.load_run(rec["id"])["status"] == "READY"
    assert execute_run(rec, storage)["status"] == "SUCCEEDED"
    assert seen == [("RUNNING", True)] and not storage.lock_path(rec["id"]).exists()
    assert liveness._key(storage, rec["id"]) not in liveness._HELD


def test_bad_input_leaves_no_lock(storage, monkeypatch):
    monkeypatch.setitem(ACTORS, "slow", Counting())
    with pytest.raises(InputError):
        prepare_run("slow", {"unknown": 1}, storage, run_id="r1")
    monkeypatch.setattr(Storage, "save_run", lambda self, rec: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        prepare_run("slow", {}, storage, run_id="r1")
    assert liveness._key(storage, "r1") not in liveness._HELD


def _old_record(storage, run_id, age):
    storage.save_run({"id": run_id, "actId": "slow", "status": "RUNNING", "itemCount": 0,
                      "createdAt": "2026-01-01T00:00:00.000Z", "defaultDatasetId": run_id})
    storage.dataset(run_id).push({"n": 1})
    folder = storage.root / "datasets" / run_id
    for p in (storage.run_path(run_id), *folder.rglob("*"), folder):
        os.utime(p, (time.time() - age,) * 2)


def test_a_record_without_a_lock_is_settled_after_a_silent_day(storage):
    """Runs of versions before 2.0 have no lock: nothing is known of them but their silence."""
    _old_record(storage, "20260101000000-0000000a", 3600)
    _old_record(storage, "20260101000000-0000000b", 90000)
    recent, old = storage.list_runs()
    assert (recent["status"], old["status"], old["itemCount"]) == ("RUNNING", "ABORTED", 1)
    assert abs(time.time() - 90000 - time.mktime(time.strptime(old["finishedAt"][:19], "%Y-%m-%dT%H:%M:%S"))
               + time.timezone) < 5                                  # when it was last heard of
    assert [e["runId"] for e in storage.purge(80000)] == [old["id"]]


def test_a_disk_without_locks_changes_nothing(storage, monkeypatch):
    def no_locks(*a):
        raise OSError(45, "not supported")
    monkeypatch.setattr(liveness.fcntl, "flock", no_locks)
    monkeypatch.setitem(ACTORS, "slow", Counting())
    rec = prepare_run("slow", {}, storage)
    assert storage.load_run(rec["id"])["status"] == "READY"
    assert execute_run(rec, storage)["status"] == "SUCCEEDED"
    monkeypatch.setattr(liveness, "fcntl", None)
    assert run_actor("slow", {}, storage)["status"] == "SUCCEEDED"


def test_a_record_that_names_another_run_settles_nothing(storage):
    """A file is the record of the run its name says, or of none: a planted one must not reach another run."""
    _old_record(storage, "20260101000000-0000000a", 90000)
    text = storage.run_path("20260101000000-0000000a").read_text()
    storage.run_path("planted").write_text(json.dumps(dict(json.loads(text), id="../../x")))
    assert [(r["id"], r["status"]) for r in storage.list_runs()] == [("20260101000000-0000000a", "ABORTED")]
