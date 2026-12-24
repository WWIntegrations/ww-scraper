"""What an older version left on the disk is read, exported, gone on with and checked by this one. The storages in
tests/data are as their versions wrote them (make_storage.py says how); a later 2.x must pass with all of them."""
import json
import shutil
import sys
from pathlib import Path

import pytest
from raw_site import RawSite

from ww_scraper import __version__
from ww_scraper.__main__ import main
from ww_scraper.actor import run_actor
from ww_scraper.archive import archive_dir, replay, verify
from ww_scraper.contract import RUN
from ww_scraper.reading import load_page
from ww_scraper.schema import check
from ww_scraper.storage import Storage
from ww_scraper.tasks import load_task, run_task

DATA = Path(__file__).parent / "data"
sys.path.insert(0, str(DATA))
from make_storage import SITE                                          # noqa: E402

VERSIONS = sorted(p.name.partition("-")[2] for p in DATA.glob("storage-*"))
WITH_ARCHIVES = [v for v in VERSIONS if v != "1.1"]


def files(root) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(Path(root).rglob("*")) if p.is_file()}


@pytest.fixture
def old(tmp_path):
    """A copy of a storage, opened: old(version), or with the address of a site in place of the one it read."""
    def copy(version, base=""):
        root = tmp_path / version
        shutil.copytree(DATA / f"storage-{version}", root)
        if base:
            [task] = (root / "tasks").glob("*.json")
            was = json.loads(task.read_text(encoding="utf-8"))["input"]["startUrls"][0].rstrip("/")
            for path in root.rglob("*"):
                if path.is_file() and path.suffix != ".gz":
                    path.write_bytes(path.read_bytes().replace(was.encode(), base.encode()))
        return Storage(root)
    return copy


def runs(storage, actor="website-content-crawler"):
    return sorted((r for r in storage.list_runs() if r["actId"] == actor), key=lambda r: r["createdAt"])


def test_there_is_a_storage_of_this_version():
    assert ".".join(__version__.split(".")[:2]) in VERSIONS


@pytest.mark.parametrize("version", VERSIONS)
def test_everything_can_be_read_and_nothing_is_changed_by_it(old, version, capsys, tmp_path):
    storage = old(version)
    before = files(storage.root)
    records = storage.list_runs()
    assert len(records) >= 3 and [e for r in records for e in check(RUN, r)] == []
    assert {r["status"] for r in records} == {"SUCCEEDED"}
    for rec in records:
        assert len(storage.dataset(rec["id"]).items()) == rec["itemCount"] > 0
        assert storage.kv(rec["id"]).get("INPUT")["startUrls"]
    [first, *_] = runs(storage)
    kept = storage.named_dataset("kept").items()
    assert [i["title"] for i in kept] == ["Home", "One", "Two", "Three"] and "zażółć" in kept[1]["markdown"]
    assert storage.kv(first["id"]).get("FAILED_REQUESTS")[0]["reason"] == "HTTP 404"
    for fmt in ("json", "jsonl", "csv", "xlsx", "xml", "html", "rss", "chunks"):
        out = tmp_path / f"out.{fmt}"
        assert main(["export", "kept", "--format", fmt, "--out", str(out), "--storage", str(storage.root)]) == 0
        assert out.stat().st_size > 200
    assert main(["runs", "--storage", str(storage.root)]) == 0
    assert first["id"] in capsys.readouterr().out
    assert files(storage.root) == before


@pytest.mark.parametrize("version", VERSIONS)
def test_an_unfinished_crawl_goes_on_where_it_stopped(old, version):
    with RawSite(SITE) as raw:
        storage = old(version, raw.base)
        cut = runs(storage)[1]
        assert cut["statusMessage"] == "stopped at maxItems=2"
        rec = run_actor(cut["actId"], None, storage, run_id=cut["id"], allow_loopback=True, options={"maxItems": 100})
        assert rec["status"] == "SUCCEEDED" and rec["createdAt"] == cut["createdAt"]
        items = storage.dataset(rec["id"]).items()
        assert [i["title"] for i in items] == ["Home", "One", "Two", "Three"]
        assert sorted(t for t in raw.asked if t != "/robots.txt" and "well-known" not in t) == ["/gone", "/three", "/two?b=2&a=1"]


@pytest.mark.parametrize("version", VERSIONS)
def test_monitors_tasks_and_shared_datasets_go_on(old, version):
    with RawSite(SITE) as raw:
        storage = old(version, raw.base)
        seen = run_actor("change-monitor", {"startUrls": [raw.base + "/"], "monitorName": "mine", "minIntervalSecs": 0}, storage,
                         allow_loopback=True)
        out = storage.kv(seen["id"]).get("OUTPUT")
        assert (out["new"], out["removed"], out["unchanged"]) == (0, 0, 3), out         # its links have another address
        assert [i["url"] for i in storage.dataset(seen["id"]).items()] == [raw.base + "/"]
        assert load_task(storage, "daily")["options"] == {"timeoutSecs": 60}
        rec = run_task(storage, "daily", allow_loopback=True)
        assert (rec["status"], rec["itemCount"], rec["taskName"]) == ("SUCCEEDED", 3, "daily")
        run_actor("website-content-crawler", {"startUrls": [raw.base + "/one"], "maxPages": 1, "minIntervalSecs": 0}, storage,
                  allow_loopback=True, options={"datasetName": "kept"})
        assert storage.named_dataset("kept").count() == 5


@pytest.mark.parametrize("version", WITH_ARCHIVES)
def test_an_archive_can_always_be_checked_and_done_again(old, version):
    storage = old(version)
    [rec] = [r for r in runs(storage) if archive_dir(storage, r["id"]).is_dir()]
    before = files(archive_dir(storage, rec["id"]))
    got = verify(storage, rec["id"])
    assert got["ok"], got
    again = replay(storage, rec["id"])
    assert again["status"] == "SUCCEEDED" and again["notArchived"] == 0 and again["same"] == rec["itemCount"] == 4
    assert files(archive_dir(storage, rec["id"])) == before


@pytest.mark.parametrize("version", WITH_ARCHIVES)
def test_a_page_can_be_quoted_by_its_old_handle(old, version):
    storage = old(version)
    [rec] = runs(storage, "read-page")
    page = load_page(storage, f"{rec['id']}:0")
    assert page.check(["The text of One, zażółć."])["allFound"] and page.about()["title"] == "One"
