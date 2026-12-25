"""A storage folder can come from somebody else: unpacked from a mail, copied from another computer, written by a
program that was led astray. Nothing in it leads out of it, passes for another run, or steers the terminal."""
import io
import json
import os
import sys
import time

import pytest
import requests

from mcp_client import Client
from ww_scraper import archive, liveness
from ww_scraper.__main__ import main
from ww_scraper.api import ScraperAPI
from ww_scraper.archive import MANIFEST, WARC, archive_dir, replay, verify
from ww_scraper.mcp import MCPServer
from ww_scraper.report import build_report
from ww_scraper.storage import Storage, StorageError
from ww_scraper.tasks import delete_task, list_tasks, load_task, save_task

RUN = "20260101000000-0000000a"
SECRET = "private notes"
LEADS_OUT = "is a link that leads out of the storage directory"


def record(storage, run_id=RUN, **more):
    """The record of a run of long ago."""
    when = "2026-01-01T00:00:00.00Z"
    storage.save_run({"id": run_id, "actId": "sitemap", "status": "SUCCEEDED", "statusMessage": "", "createdAt": when,
                      "startedAt": when, "finishedAt": when, "itemCount": 0, "stats": {}, "options": {},
                      "defaultDatasetId": run_id, "defaultKeyValueStoreId": run_id, **more})


@pytest.fixture
def outside(tmp_path):
    """A folder of the user, with a file for every name that is looked for."""
    folder = tmp_path / "outside"
    names = ("items.jsonl", "schema.json", "requests.jsonl", "a", "a.json", ".schema.json", ".lock", f"{RUN}.json",
             f"{RUN}.log", f"{RUN}.lock", f"{RUN}.html", "t.json", WARC, "index.jsonl", MANIFEST, ".meta/a.json",
             f"{RUN}/items.jsonl", f"{RUN}/a", f"{RUN}/runs/x.json")
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"id": RUN, "name": "t", "actId": "sitemap", "status": "RUNNING", "note": SECRET}) + "\n")
    return folder


def content(folder) -> dict:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def link(storage, name, target):
    path = storage.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path)
    return path


# name in the storage, what it is a link to, and everything that goes through it
THROUGH = {
    "a dataset": ("datasets/x", "", [
        lambda s: s.dataset("x").items(), lambda s: s.dataset("x").push([{"a": 1}]), lambda s: s.dataset("x").set_schema({}),
        lambda s: s.find_dataset("x"), lambda s: s.storage_info("datasets", "x"), lambda s: s.delete_storage("datasets", "x")]),
    "its items": ("datasets/x/items.jsonl", "items.jsonl", [
        lambda s: s.dataset("x").items(), lambda s: s.dataset("x").push([{"a": 1}]), lambda s: s.dataset("x").go_back(1)]),
    "its schema": ("datasets/x/schema.json", "schema.json", [lambda s: s.dataset("x").set_schema({"a": 1})]),
    "records": ("key_value_stores/x", "", [
        lambda s: s.kv("x").get("a"), lambda s: s.kv("x").set("a", 1), lambda s: s.kv("x").delete("a"),
        lambda s: s.kv("x").set_schema({}), lambda s: s.delete_storage("key-value-stores", "x")]),
    "a record": ("key_value_stores/x/a", "a", [
        lambda s: s.kv("x").get("a"), lambda s: s.kv("x").set("a", 1), lambda s: s.kv("x").about("a"),
        lambda s: s.kv("x").delete("a"), lambda s: s.kv("x").update("a", lambda v: 1)]),
    "the types of records": ("key_value_stores/x/.meta", ".meta", [
        lambda s: s.kv("x").set("a", 1), lambda s: s.kv("x").get("a")]),
    "the lock of records": ("key_value_stores/x/.lock", ".lock", [lambda s: s.kv("x").update("a", lambda v: 1)]),
    "a queue": ("request_queues/x", "", [lambda s: s.queue("x").add("https://a.test/")]),
    "its log": ("request_queues/x/requests.jsonl", "requests.jsonl", [lambda s: s.queue("x").add("https://a.test/")]),
    "a run": (f"runs/{RUN}.json", f"{RUN}.json", [
        lambda s: s.load_run(RUN), lambda s: record(s), lambda s: s.delete_run(RUN), lambda s: build_report(s, RUN)]),
    "its messages": (f"runs/{RUN}.log", f"{RUN}.log", [lambda s: s.log_path(RUN)]),
    "its lock": (f"runs/{RUN}.lock", f"{RUN}.lock", [lambda s: liveness.hold(s, RUN), lambda s: liveness.held(s, RUN)]),
    "all runs": ("runs", "", [lambda s: s.load_run(RUN), lambda s: record(s)]),
    "a task": ("tasks/t.json", "t.json", [
        lambda s: load_task(s, "t"), lambda s: save_task(s, "t", "sitemap", {"startUrls": ["https://a.test/"]}),
        lambda s: delete_task(s, "t")]),
    "all datasets": ("datasets", "", [
        lambda s: s.dataset(RUN).items(), lambda s: s.list_storages("datasets"), lambda s: s.delete_storage("datasets", RUN)]),
    "the archive of a run": (f"archives/{RUN}", "", [lambda s: archive_dir(s, RUN), lambda s: verify(s, RUN)]),
    "archived pages": (f"archives/{RUN}/{WARC}", WARC, [lambda s: archive_dir(s, RUN)]),
}


@pytest.mark.parametrize("name", THROUGH)
def test_a_link_out_of_the_storage_is_not_followed(storage, outside, name):
    place, target, ways = THROUGH[name]
    path, before = link(storage, place, outside / target), content(outside)
    for through in ways:
        with pytest.raises(StorageError, match=LEADS_OUT) as e:
            through(storage)
        assert str(path) in str(e.value)
    assert content(outside) == before and path.is_symlink()


def test_a_list_leaves_out_what_is_not_in_the_storage(storage, outside):
    """One link does not take the rest with it."""
    record(storage)
    storage.kv("mine").set("b", 1)
    storage.dataset("mine").push([{"a": 1}])
    save_task(storage, "mine", "sitemap", {"startUrls": ["https://a.test/"]})
    before = content(outside)
    for name, target in ((f"runs/{RUN[:-1]}b.json", f"{RUN}.json"), ("key_value_stores/mine/a", "a"),
                         ("datasets/x", ""), ("tasks/t.json", "t.json"), ("key_value_stores/x", "")):
        link(storage, name, outside / target)
    assert [r["id"] for r in storage.list_runs()] == [RUN] and [t["name"] for t in list_tasks(storage)] == ["mine"]
    assert storage.kv("mine").keys() == ["b"]
    assert [d["id"] for d in storage.list_storages("datasets")] == ["mine"] == [
        d["id"] for d in storage.list_storages("key-value-stores")]
    assert content(outside) == before


def test_the_lock_of_a_run_cannot_name_a_file_to_delete(storage, outside):
    """A record that says RUNNING is settled as soon as anybody lists the runs, and its lock file goes then."""
    record(storage, status="RUNNING")
    link(storage, f"runs/{RUN}.lock", outside / "a")
    before = content(outside)
    assert storage.list_runs() == [] and content(outside) == before
    inner = storage.runs_dir / f"{RUN}.lock"
    inner.unlink()
    storage.dataset("leads").push([{"a": 1}])
    os.symlink(storage.dataset("leads").file, inner)                    # in the storage: only the link goes
    assert storage.list_runs()[0]["status"] == "ABORTED" and storage.dataset("leads").items() == [{"a": 1}]


def test_links_that_stay_in_the_storage_work(storage, tmp_path):
    storage.dataset(RUN).push([{"a": 1}])
    link(storage, "datasets/latest", RUN)
    assert storage.dataset("latest").items() == [{"a": 1}] and storage.storage_info("datasets", "latest")["itemCount"] == 1
    assert storage.delete_storage("datasets", "latest") and storage.dataset(RUN).items() == [{"a": 1}]
    os.symlink(storage.root, tmp_path / "elsewhere")                    # and the storage may itself be one
    there = Storage(tmp_path / "elsewhere")
    there.kv("mine").set("a", 1)
    assert there.dataset(RUN).items() == [{"a": 1}] and storage.kv("mine").get("a") == 1


def test_nothing_is_purged_through_a_link(storage, outside):
    record(storage)
    later = f"{RUN[:-1]}b"
    record(storage, later)
    storage.dataset(RUN).push([{"a": 1}])
    path, before = link(storage, f"key_value_stores/{later}", outside), content(outside)
    with pytest.raises(StorageError, match=LEADS_OUT):
        storage.purge(3600)
    assert storage.dataset(RUN).items() == [{"a": 1}] and len(storage.list_runs()) == 2         # looked at before the first goes
    path.unlink()
    assert [r["runId"] for r in storage.purge(3600)] == [RUN, later] and storage.list_runs() == []
    assert content(outside) == before and not storage.dataset(RUN).path.exists()


def test_every_door_says_what_is_wrong(storage, outside, capsys):
    record(storage)
    link(storage, f"datasets/{RUN}", outside)
    link(storage, "key_value_stores/x", outside)
    link(storage, f"reports/{RUN}.html", outside / f"{RUN}.html")
    before = content(outside)
    for command in (["export", RUN], ["read", f"{RUN}:0"], ["purge", "--older-than", "1d"]):
        assert main([*command, "--storage", str(storage.root)]) in (1, 2)
        said = capsys.readouterr()
        assert LEADS_OUT in said.err and SECRET not in said.out + said.err
    api = ScraperAPI(storage, port=0, no_auth=True)
    api.start()
    try:
        for path in (f"/v2/datasets/{RUN}/items", "/v2/key-value-stores/x/records/a"):
            answer = requests.get(api.url + path, timeout=10)
            assert answer.status_code == 500 and answer.json()["error"]["type"] == "storage-refused"
            assert LEADS_OUT in answer.json()["error"]["message"] and SECRET not in answer.text
        assert requests.put(api.url + "/v2/key-value-stores/x/records/a", data=b"1", timeout=10).status_code == 500
    finally:
        api.shutdown()
    assert "Traceback" not in capsys.readouterr().err
    with Client(MCPServer(storage)) as c:
        for tool, args in (("get_record", {"store": "x", "key": "a"}), ("get_dataset_items", {"dataset": RUN}),
                           ("read_page", {"page": f"{RUN}:0"})):
            answer = c.tool(tool, **args)
            assert answer["isError"] and LEADS_OUT in answer["content"][0]["text"] and SECRET not in json.dumps(answer)
    (storage.root / "datasets" / RUN).unlink()
    assert main(["report", RUN, "--storage", str(storage.root)]) == 2 and LEADS_OUT in capsys.readouterr().err
    assert content(outside) == before


def test_a_replay_stays_in_the_storage(site, storage, outside):
    from ww_scraper.actor import run_actor
    rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/about"], "maxDepth": 0, "minIntervalSecs": 0},
                    storage, allow_loopback=True, options={"archive": True})
    path, before = link(storage, f"replays/{rec['id']}", outside), content(outside)
    with pytest.raises(StorageError, match=LEADS_OUT):
        replay(storage, rec["id"])
    path.unlink()
    assert replay(storage, rec["id"])["same"] == 1 and content(outside) == before


# --- records ------------------------------------------------------------------------------------

def test_the_id_of_a_run_has_one_spelling(storage):
    """A disk that takes "A" for "a" gives the files of a run to whoever asks for them in capitals."""
    record(storage, status="RUNNING")
    storage.kv(RUN).set("OUTPUT", "real")
    assert liveness.hold(storage, RUN)
    capital = RUN.upper()
    try:
        for way in (storage.dataset, storage.kv, storage.queue, storage.run_path, storage.named_dataset,
                    lambda i: storage.delete_storage("datasets", i)):
            with pytest.raises(StorageError):
                way(capital)
        assert storage.load_run(capital) is None and storage.find_dataset(capital) is None
        api = ScraperAPI(storage, port=0, no_auth=True)
        api.start()
        try:
            address = f"{api.url}/v2/key-value-stores/{capital}"
            assert requests.put(address + "/records/OUTPUT", data=b"other", timeout=10).status_code == 400
            assert requests.delete(address, timeout=10).status_code == 404
        finally:
            api.shutdown()
        assert storage.kv(RUN).get("OUTPUT") == "real"
    finally:
        liveness.release(storage, RUN)
    storage.named_dataset("Leads").push([{"a": 1}])                     # a name may have capitals
    assert storage.find_dataset("Leads").items() == [{"a": 1}]


def test_a_record_counts_for_the_run_its_file_is_named_after(storage):
    record(storage, status="RUNNING")
    record(storage, f"{RUN[:-1]}b")
    storage.dataset(RUN).push([{"a": 1}])
    assert liveness.hold(storage, RUN)
    try:
        old = json.loads(storage.run_path(f"{RUN[:-1]}b").read_text())
        for name, rec in ((f"{RUN[:-1]}c", {**old, "id": RUN}), ("copy", old), (f"{RUN[:-1]}d", [old]), (f"{RUN[:-1]}e", 5),
                          (f"{RUN[:-1]}f", {**old, "id": f"{RUN[:-1]}f", "status": []}), ("with a space", old)):
            (storage.runs_dir / f"{name}.json").write_text(json.dumps(rec))
        assert [(r["id"], r["status"]) for r in storage.list_runs()] == [(RUN, "RUNNING"), (f"{RUN[:-1]}b", "SUCCEEDED")]
        assert [r["runId"] for r in storage.purge(3600)] == [f"{RUN[:-1]}b"] and storage.dataset(RUN).items() == [{"a": 1}]
        assert storage.load_run(f"{RUN[:-1]}c") is None and storage.load_run(f"{RUN[:-1]}d") is None
    finally:
        liveness.release(storage, RUN)


def test_a_stored_type_writes_no_header(storage):
    kv = storage.kv("mine")
    kv.set("a", b"<script>", "text/html\r\nX-Planted: yes\r\n\r\n<script>")
    api = ScraperAPI(storage, port=0, no_auth=True)
    api.start()
    try:
        answer = requests.get(api.url + "/v2/key-value-stores/mine/records/a", timeout=10)
        assert answer.headers["Content-Type"] == "application/octet-stream" and "X-Planted" not in answer.headers
        assert answer.content == b"<script>" and answer.headers["Content-Security-Policy"] == "sandbox"
    finally:
        api.shutdown()
    for kind in ("text/plain; charset=utf-8", "image/svg+xml", "application/ld+json;profile=\"https://a.test/x y\"", "text/x"):
        kv.set("a", b"1", kind)
        assert kv.get_record("a") == (b"1", kind)
    for kind in ("text", "text/plain; name=\u017c", "a/b; c", "text/plain\n", 5, None, ["text/plain"]):
        (kv.path / ".meta" / "a.json").write_text(json.dumps({"contentType": kind}))
        assert kv.get_record("a") == (b"1", "application/octet-stream")


# --- archives -----------------------------------------------------------------------------------

def test_a_file_that_was_added_is_found_without_the_record_of_the_run(site, storage):
    from ww_scraper.actor import run_actor
    page = {"startUrls": [site.base + "/about"], "maxDepth": 0, "minIntervalSecs": 0}
    rec = run_actor("pipeline", {"steps": [{"actor": "website-content-crawler", "input": page}]}, storage, allow_loopback=True,
                    options={"archive": True})
    rid, [child] = rec["id"], rec["childRunIds"]
    root = rec["archive"]["root"]
    storage.run_path(rid).unlink()                          # as in a copy of the results alone
    assert verify(storage, rid, root) == {**verify(storage, rid), "ok": True, "problems": []}
    for run in (rid, child):
        storage.kv(run).set("ADDED", "x")
        assert f"key_value_stores/{run}/ADDED: added after the run" in verify(storage, rid, root)["problems"]
        storage.kv(run).delete("ADDED")
    # an archive of 1.x says nothing about the runs: the names of the files do
    path = archive_dir(storage, rid) / MANIFEST
    manifest = json.loads(path.read_text())
    assert manifest.pop("runs") == [rid, child]
    manifest["root"] = archive._root({k: v for k, v in manifest.items() if k != "root"})
    path.write_text(json.dumps(manifest))
    storage.dataset(child).push([{"a": 1}])
    assert verify(storage, rid)["problems"] == [f"datasets/{child}/items.jsonl: changed"]
    storage.kv(child).set("ADDED", "x")
    assert any("ADDED: added" in p for p in verify(storage, rid)["problems"])


def test_a_run_that_names_itself_ends(storage):
    others = [f"{RUN[:-2]}{i:02x}" for i in range(40)]
    for run in others:
        record(storage, run, childRunIds=others * 3 + [run, 5, None, "../x"])
    started = time.monotonic()
    folder = archive_dir(storage, others[0])
    folder.mkdir(parents=True)
    archive.write_manifest(storage, storage.load_run(others[0]))
    assert verify(storage, others[0])["problems"] == [] and time.monotonic() - started < 5
    assert set(json.loads((folder / MANIFEST).read_text())["runs"]) == set(others)


# --- the terminal -------------------------------------------------------------------------------

EVIL = "\x1b]0;taken\x07\x1b[2J\x9b31mred\u202eback\u2066x\x85\u2028"


class Terminal(io.TextIOWrapper):
    def __init__(self):
        super().__init__(io.BytesIO(), encoding="utf-8", newline="")

    def isatty(self):
        return True

    @property
    def shown(self) -> str:
        self.flush()
        return self.buffer.getvalue().decode("utf-8")


def codes(text: str) -> set:
    return {ch for ch in text if ch not in "\n\t" and (ord(ch) < 32 or 127 <= ord(ch) < 160 or ch in "\u202e\u2066\u2028")}


def test_a_storage_does_not_steer_the_terminal(storage, capsys):
    record(storage, statusMessage=EVIL, actId="x" + EVIL, startedAt=EVIL)
    save_task(storage, "t", "sitemap", {"startUrls": ["https://a.test/"]})
    path = storage.root / "tasks" / "t.json"
    task = json.loads(path.read_text())
    path.write_text(json.dumps({**task, "actId": EVIL, "modifiedAt": EVIL, "options": {EVIL: EVIL}, "input": {EVIL: EVIL}}))
    where = ["--storage", str(storage.root)]
    for command in (["runs"], ["task", "list"], ["task", "show", "t"], ["task", "run", "t"], ["replay", RUN], ["report", RUN],
                    ["purge", "--older-than", "1d", "--dry-run"], ["purge", "--older-than", "1d"]):
        main([*command, *where])
        said = capsys.readouterr()
        assert said.out + said.err and not codes(said.out + said.err), command
    assert json.loads(path.read_text())["input"] == {EVIL: EVIL}


@pytest.mark.parametrize("fmt", ["json", "jsonl", "csv", "xml", "html", "rss", "chunks"])
def test_an_export_does_not_steer_the_terminal(storage, monkeypatch, fmt):
    item = {"url": "https://a.test/", "title": f"10\u00a0000 z\u0142 \U0001f600 {EVIL} end\ttab\r\n2",
            "markdown": f"# A\n\n{EVIL}"}
    storage.dataset("x").push([item])
    command = ["export", "x", "--format", fmt, "--storage", str(storage.root)]
    screen = Terminal()
    monkeypatch.setattr(sys, "stdout", screen)
    assert main(command) == 0 and not codes(screen.shown) and screen.shown.endswith("\n")
    if fmt != "chunks":
        assert "10\u00a0000 z\u0142 \U0001f600" in screen.shown
    if fmt == "json":                                                   # nothing is lost: every reader turns it back
        assert json.loads(screen.shown) == [item]
    pipe = Terminal()
    monkeypatch.setattr(pipe, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(sys, "stdout", pipe)
    assert main(command) == 0
    assert pipe.shown.encode("utf-8") == storage.dataset("x").export(fmt)[0]            # a file or a pipe gets it as it is
