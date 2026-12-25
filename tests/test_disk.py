"""A disk that is full, that cannot be written, or that lost power in the middle of a write. What was stored
stays readable, nothing that comes after it is lost, a run ends, and people are told why. Offline."""
import errno
import gzip
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path

import pytest
import requests

from mcp_client import Client
from ww_scraper import actor as actor_module
from ww_scraper import storage as storage_module
from ww_scraper.__main__ import main
from ww_scraper.actor import Actor, RunLog, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.api import ScraperAPI
from ww_scraper.archive import INDEX, WARC, ArchiveReader, ArchiveWriter
from ww_scraper.crawler import _hits_every_page
from ww_scraper.launcher import Launcher
from ww_scraper.mcp import MCPServer
from ww_scraper.storage import Dataset, KeyValueStore, RequestQueue, Storage

ROOT = Path(__file__).resolve().parents[1]
FULL = "No space left on device"


def cuts(path):
    """Leaves the file as it is after a write that stopped at each of its bytes."""
    whole = path.read_bytes()
    for end in range(len(whole) + 1):
        path.write_bytes(whole[:end])
        yield whole[:end]


# -- a write that was cut off -----------------------------------------------------------------------

def test_a_cut_costs_a_dataset_only_the_item_that_was_being_written(tmp_path):
    data = Dataset(tmp_path, "d")
    items = [{"n": 1}, {"n": 2, "text": "zażółć gęślą \u2028 jaźń 😀"}, {"n": 3, "in": {"a": [1, 2]}}]
    ends = []
    for item in items:
        data.push(item)
        ends.append(data.file.stat().st_size)
    for left in cuts(data.file):
        kept = [item for item, end in zip(items, ends) if len(left) >= end - 1]     # only its newline may be missing
        assert data.items() == kept and data.count() == len(kept)
        data.push([{"n": 8}, {"n": 9}])
        assert data.items() == kept + [{"n": 8}, {"n": 9}]
        assert data.file.read_bytes().startswith(left)                              # nothing that was there is touched


@pytest.mark.parametrize("rest", [b"\0" * 5000, b'{"n": 2, "text": "' + b"x" * 200_000, b"\xc5", b" "])
def test_whatever_a_power_cut_leaves_at_the_end_does_no_harm(tmp_path, rest):
    data = Dataset(tmp_path, "d")
    data.push({"n": 1})
    with open(data.file, "ab") as fh:
        fh.write(rest)
    assert data.items() == [{"n": 1}]
    data.push({"n": 3})
    assert data.items() == [{"n": 1}, {"n": 3}] and data.count() == 2
    assert data.items(offset=1) == [{"n": 3}]


def test_a_cut_costs_a_queue_only_the_event_that_was_being_written(tmp_path):
    queue = RequestQueue(tmp_path, "q")
    queue.add("https://a.example/zażółć")
    queue.add("https://a.example/2")
    queue.mark_handled(queue.fetch_next(), page=("https://a.example/zażółć", "https://a.example/ż", ""))
    for left in cuts(queue.file):
        events = left.count(b"\n")
        again = RequestQueue(tmp_path, "q")
        assert again.total_count >= min(events, 2) and again.handled_count >= events - 2
        again.add("https://a.example/3")
        assert [r["url"] for r in RequestQueue(tmp_path, "q").list_requests()][-1] == "https://a.example/3"


def test_a_run_that_was_cut_off_in_a_letter_can_be_settled_and_read(storage):
    run_id = "20261224000000-0123abcd"
    storage.save_run({"id": run_id, "actId": "sitemap", "status": "RUNNING", "itemCount": 0})
    storage.lock_path(run_id).touch()                                               # its process is gone
    storage.dataset(run_id).push([{"n": 1}])
    with open(storage.dataset(run_id).file, "ab") as fh:
        fh.write('{"text": "ż'.encode()[:-1])
    assert (storage.load_run(run_id)["status"], storage.load_run(run_id)["itemCount"]) == ("ABORTED", 1)


# -- a disk that is full ----------------------------------------------------------------------------

LIMITED = """
import errno, resource, sys
from pathlib import Path
from ww_scraper.storage import Dataset, atomic_write
data = Dataset(sys.argv[1], "d")
data.push({"n": 1})
size, hard = data.file.stat().st_size, resource.getrlimit(resource.RLIMIT_FSIZE)[1]
resource.setrlimit(resource.RLIMIT_FSIZE, (size + 10, hard))            # ten more bytes fit into a file
for store in (lambda: data.push([{"n": 2}, {"n": 3, "text": "x" * 9000}]),
              lambda: atomic_write(Path(sys.argv[1], "one.json"), b"x" * 9000)):
    try:
        store()
    except OSError as e:
        print(errno.errorcode[e.errno], data.file.stat().st_size - size, data.count())
resource.setrlimit(resource.RLIMIT_FSIZE, (hard, hard))
data.push({"n": 4})
"""


def test_a_write_the_system_refuses_in_the_middle_costs_only_itself(tmp_path):
    """No stand-in for the disk: the system itself takes ten bytes and refuses the rest."""
    pytest.importorskip("resource")
    done = subprocess.run([sys.executable, "-c", LIMITED, str(tmp_path)], capture_output=True, text=True, timeout=60,
                          cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert (done.stdout.splitlines(), done.stderr) == (["EFBIG 10 2", "EFBIG 10 2"], "")
    assert Dataset(tmp_path, "d").items() == [{"n": 1}, {"n": 2}, {"n": 4}]
    assert [p.name for p in tmp_path.iterdir()] == ["datasets"]                     # no part of one.json


class Disk:
    """A disk that is full on demand: a write takes half of its bytes and fails."""
    full = False
    refuses = 0                         # how many writes fail before there is room again; 0: all of them

    def write(self, real, path, data):
        if not self.full:
            return real(path, data)
        if self.refuses:
            self.refuses -= 1
            self.full = self.refuses > 0
        if real.__name__ == "append_lines":
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "ab") as fh:
                fh.write(data[:len(data) // 2])
        raise OSError(errno.ENOSPC, FULL)


@pytest.fixture
def disk(monkeypatch):
    it = Disk()
    for name in ("atomic_write", "append_lines"):
        real = getattr(storage_module, name)
        monkeypatch.setattr(storage_module, name, lambda path, data, _real=real: it.write(_real, path, data))
    return it


class Lines(list):
    """What a run says on the terminal."""
    write = list.append

    def flush(self):
        pass


def actor(monkeypatch, run, name="test-disk"):
    """An actor of this test; run(ctx) does the work."""
    made = type("Made", (Actor,), {"name": name, "input_schema": {"type": "object", "properties": {}},
                                   "run": lambda self, ctx: run(ctx)})()
    monkeypatch.setitem(ACTORS, name, made)
    return name


def three_items(disk, full_at, refuses=0):
    def run(ctx):
        ctx.use_state({"seen": 0})
        ctx.record_failure("https://a.example/gone", "HTTP 404")
        for n in range(3):
            if n == full_at:
                disk.full, disk.refuses = True, refuses
            ctx.push_data({"n": n, "text": "zażółć"})
    return run


def test_a_run_on_a_full_disk_ends_and_says_why(storage, disk, monkeypatch):
    said = Lines()
    rec = run_actor(actor(monkeypatch, three_items(disk, 2, refuses=1)), {}, storage, log_stream=said)
    assert (rec["status"], rec["itemCount"]) == ("FAILED", 2)
    assert rec["statusMessage"] == f"cannot use the storage directory: {FULL}"
    assert storage.load_run(rec["id"]) == rec                                       # there was room for its end
    assert [item["n"] for item in storage.dataset(rec["id"]).items()] == [0, 1]
    assert storage.kv(rec["id"]).get("FAILED_REQUESTS") and storage.kv(rec["id"]).get("STATE") == {"seen": 0}
    assert rec["statusMessage"] in "".join(said) and "Traceback" not in "".join(said)
    assert rec["statusMessage"] in storage.log_path(rec["id"]).read_text()


def test_a_run_ends_even_when_its_end_cannot_be_stored(storage, disk, monkeypatch):
    told = []
    monkeypatch.setattr("ww_scraper.webhooks.dispatch",
                        lambda rec, hooks, event=None, **kw: told.append((event, rec["status"])) or [])
    rec = run_actor(actor(monkeypatch, three_items(disk, 1)), {}, storage,
                    webhooks=[{"requestUrl": "https://a.example/hook"}])
    assert (rec["status"], rec["itemCount"], bool(rec["finishedAt"])) == ("FAILED", 1, True)
    assert rec["statusMessage"] == f"cannot use the storage directory: {FULL}"
    assert told == [("ACTOR.RUN.CREATED", "RUNNING"), (None, "FAILED")]             # who waits for it hears it
    assert not actor_module._LIVE
    disk.full = False
    assert storage.load_run(rec["id"])["status"] == "ABORTED"                       # all that a later reader can know
    assert storage.dataset(rec["id"]).items() == [{"n": 0, "text": "zażółć"}]


def test_a_run_goes_on_from_where_the_disk_was_full(storage, disk, monkeypatch):
    def run(ctx):
        state = ctx.use_state({"next": 0})
        while state["next"] < 5:
            if state["next"] == 3 and not ctx.record.get("resumedFrom"):
                disk.full, disk.refuses = True, 1
            ctx.push_data({"n": state["next"]})
            state["next"] += 1
    name = actor(monkeypatch, run)
    rec = run_actor(name, {}, storage)
    assert rec["status"] == "FAILED"
    rec = run_actor(name, None, storage, run_id=rec["id"])
    assert (rec["status"], rec["itemCount"]) == ("SUCCEEDED", 5)
    assert [item["n"] for item in storage.dataset(rec["id"]).items()] == [0, 1, 2, 3, 4]


def test_a_state_that_json_cannot_hold_does_not_cost_the_list_of_failures(storage, monkeypatch):
    def run(ctx):
        state = ctx.use_state()
        state["inside"] = state
        ctx.record_failure("https://a.example/gone", "HTTP 404")
    rec = run_actor(actor(monkeypatch, run), {}, storage)
    assert rec["status"] == "FAILED" and storage.load_run(rec["id"]) == rec
    assert [f["url"] for f in storage.kv(rec["id"]).get("FAILED_REQUESTS")] == ["https://a.example/gone"]


def test_state_that_cannot_be_saved_for_a_while_is_saved_later(storage, disk, monkeypatch):
    def run(ctx):
        state = ctx.use_state(persist_secs=0.02)
        disk.full, disk.refuses = True, 3
        state["n"] = 1
        end = time.monotonic() + 10
        while ctx.kv.get("STATE") is None and time.monotonic() < end:
            time.sleep(0.01)
        assert ctx.kv.get("STATE") == {"n": 1}
    broken = []
    monkeypatch.setattr(threading, "excepthook", broken.append)
    rec = run_actor(actor(monkeypatch, run), {}, storage)
    assert (rec["status"], broken) == ("SUCCEEDED", [])
    assert storage.log_path(rec["id"]).read_text().count("state not saved: cannot use the storage directory") == 3


def test_runs_that_wait_for_their_turn_do_not_hang_on_a_full_disk(storage, disk, monkeypatch):
    name = actor(monkeypatch, lambda ctx: time.sleep(0.05))
    launcher = Launcher(storage, max_runs=1)
    records = [actor_module.prepare_run(name, {}, storage) for _ in range(3)]
    disk.full = True
    for rec in records:
        launcher.launch(rec)
    for rec in records:
        launcher.wait(rec["id"], 20)
        assert not launcher.working(rec["id"]) and rec["status"] == "FAILED"


def test_the_log_never_ends_a_run(tmp_path):
    (tmp_path / "file").write_text("")
    said = Lines()
    RunLog(tmp_path / "file" / "run.log", said).info("said all the same")
    assert "said all the same" in "".join(said)


def test_an_error_of_the_network_costs_the_page_and_one_of_the_disk_the_run():
    network = [requests.ConnectionError("no"), ConnectionRefusedError(errno.ECONNREFUSED, "refused"), TimeoutError("late"),
               urllib.error.URLError("no answer"), urllib.error.HTTPError("https://a.example/", 404, "Not Found", {}, None),
               ssl.SSLError(5, "the peer has gone"), ValueError("no price")]
    here = [OSError(errno.ENOSPC, FULL), PermissionError(errno.EACCES, "Permission denied", "/x/items.jsonl"),
            MemoryError(), FileNotFoundError(errno.ENOENT, "No such file or directory", "prices.csv")]
    assert not any(map(_hits_every_page, network)) and all(map(_hits_every_page, here))


# -- archives ---------------------------------------------------------------------------------------

def archived(folder, pages) -> None:
    writer = ArchiveWriter(folder, "run")
    for url in pages:
        writer.response("GET", url, 200, [("Content-Type", "text/html")], f"<p>{url}</p>".encode())


@pytest.mark.parametrize("cut", ["the record", "its line in the index", "a part of that line", "nothing"])
def test_an_archive_goes_on_after_a_crash(tmp_path, cut):
    urls = [f"https://a.example/{n}" for n in range(4)]
    archived(tmp_path, urls[:2])
    warc, index = tmp_path / WARC, tmp_path / INDEX
    rows = index.read_bytes().splitlines(keepends=True)
    if cut == "the record":
        warc.write_bytes(warc.read_bytes()[:-7])
    if cut in ("the record", "its line in the index"):
        index.write_bytes(b"".join(rows[:-1]))
    elif cut == "a part of that line":
        index.write_bytes(b"".join(rows)[:-30])
    lost = cut != "nothing"
    reader = ArchiveReader(tmp_path)                                                # as the crash left it
    assert [reader.response("GET", url) is None for url in urls[:2]] == [False, lost]
    archived(tmp_path, urls[2:])                                                    # the run was resumed
    reader = ArchiveReader(tmp_path)
    assert [reader.response("GET", url) is None for url in urls] == [False, lost, False, False]
    if cut != "the record":
        with gzip.open(warc) as fh:                                                 # other programs read all of it
            assert fh.read().count(b"WARC/1.1\r\n") == 6


# -- what people and programs are told --------------------------------------------------------------

@pytest.fixture
def nowhere(tmp_path):
    """A storage directory that can never exist, not even for root: its parent is a file."""
    (tmp_path / "file").write_text("")
    return tmp_path / "file" / "storage"


def refusal(folder) -> str:
    return (f"cannot use the storage directory {folder}: Not a directory. "
            "Name another one with --storage DIR or WW_SCRAPER_STORAGE_DIR")


SITEMAP = '{"startUrls": ["https://a.example/"]}'


@pytest.mark.parametrize("words", [["read", "https://a.example/"], ["run", "sitemap", "--input", SITEMAP],
                                   ["task", "save", "mine", "sitemap", "--input", SITEMAP]])
def test_the_command_line_says_it_in_one_sentence(nowhere, capsys, words):
    assert main([*words, "--storage", str(nowhere)]) == 2
    assert capsys.readouterr() == ("", refusal(nowhere) + "\n")


@pytest.mark.parametrize("words, said", [
    (["run", "sitemap", "--input-file", "no-such.json"], "no-such.json: No such file or directory\n"),
    (["task", "save", "mine", "sitemap", "--input-file", "no-such.json"], "no-such.json: No such file or directory\n"),
    (["export", "d", "--out", "no-such/items.json"], "no-such/items.json: No such file or directory\n")])
def test_other_files_are_named_too(tmp_path, capsys, monkeypatch, words, said):
    monkeypatch.chdir(tmp_path)
    Storage(tmp_path / "here").dataset("d").push({"n": 1})
    assert main([*words, "--storage", "here"]) == 2
    assert capsys.readouterr().err == said


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="only Linux has a file that is always full")
def test_a_full_disk_names_the_file_that_did_not_fit(tmp_path, capsys):
    Storage(tmp_path).dataset("d").push({"text": "x" * 100_000})
    assert main(["export", "d", "--out", "/dev/full", "--storage", str(tmp_path)]) == 2
    assert capsys.readouterr().err == f"/dev/full: {FULL}\n"


def test_a_port_that_is_taken_is_said(tmp_path, capsys):
    api = ScraperAPI(Storage(tmp_path), port=0)
    try:
        for command in (["serve", "--storage", str(tmp_path)], ["testsite"]):
            assert main([*command, "--port", str(api.port)]) == 2
            err = capsys.readouterr().err
            assert err.startswith(f"port {api.port}: ") and err.endswith(". Name another one with --port\n")
    finally:
        api.httpd.server_close()


def test_the_mcp_server_tells_the_agent(nowhere):
    with Client(MCPServer(Storage(nowhere))) as c:
        for name, args in (("read_page", {"page": "https://a.example/"}),
                           ("call_actor", {"name": "sitemap", "input": json.loads(SITEMAP)})):
            answer = c.result("tools/call", {"name": name, "arguments": args})
            assert (answer["isError"], answer["content"][0]["text"]) == (True, refusal(nowhere)), name


@pytest.fixture
def api(nowhere):
    a = ScraperAPI(Storage(nowhere), port=0, no_auth=True)
    a.start()
    yield a
    a.shutdown()


def test_the_api_answers_when_the_storage_refuses(api, nowhere):
    head = {"Content-Type": "application/json"}
    asked = [requests.post(api.url + path, data=body, headers=head, timeout=10)
             for path, body in (("/v2/acts/sitemap/runs", SITEMAP), ("/v2/acts/sitemap/run-sync", SITEMAP),
                                ("/v2/actor-tasks", '{"name": "t", "actId": "sitemap", "input": %s}' % SITEMAP))]
    asked.append(requests.put(api.url + "/v2/key-value-stores/mine/records/a", data=b"1", timeout=10))
    for answer in asked:
        assert answer.status_code == 500, answer.url
        assert answer.json() == {"error": {"type": "storage-refused", "message": refusal(nowhere)}}


def test_the_api_answers_after_an_error_nobody_expected(api, monkeypatch, capsys):
    def broken(self):
        raise RuntimeError("the inside of this bug")
    monkeypatch.setattr(Storage, "list_runs", broken)
    answer = requests.get(api.url + "/v2/actor-runs", timeout=10)
    assert (answer.status_code, answer.json()["error"]["type"]) == (500, "internal-error")
    assert "inside of this bug" not in answer.text and "inside of this bug" in capsys.readouterr().err
    assert requests.get(api.url + "/v2/acts", timeout=10).status_code == 200


def test_an_answer_that_fails_on_its_way_out_is_an_error(storage, monkeypatch):
    storage.kv("mine").set("a", b"1")
    monkeypatch.setattr(KeyValueStore, "get_record", lambda self, key: (b"1", "text/plain; name=\u017c"))
    a = ScraperAPI(storage, port=0, no_auth=True)
    a.start()
    try:
        answer = requests.get(a.url + "/v2/key-value-stores/mine/records/a", timeout=10)
        assert (answer.status_code, answer.json()["error"]["type"]) == (500, "internal-error")
        assert "Content-Security-Policy" not in answer.headers                      # nothing of the answer that failed
    finally:
        a.shutdown()
