import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "bench_freshness", Path(__file__).resolve().parent.parent / "bench" / "freshness.py")
fresh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fresh)


def _bench(root, name, payload):
    d = root / name
    d.mkdir(parents=True)
    (d / "results.json").write_text(json.dumps(payload))


def test_fresh_results_pass(tmp_path, capsys):
    _bench(tmp_path, "a", {"date": "2026-12-01"})
    _bench(tmp_path, "b", {"date": "2026-10-01"})
    code = fresh.main(["--root", str(tmp_path), "--today", "2026-12-12"])
    assert code == 0
    assert "ok" in capsys.readouterr().out


def test_old_result_fails(tmp_path, capsys):
    _bench(tmp_path, "a", {"date": "2026-12-01"})
    _bench(tmp_path, "old", {"date": "2026-08-01"})
    code = fresh.main(["--root", str(tmp_path), "--today", "2026-12-12"])
    out = capsys.readouterr().out
    assert code == 1 and "STALE" in out


def test_limit_is_configurable_and_boundary_is_inclusive(tmp_path):
    _bench(tmp_path, "a", {"date": "2026-12-02"})
    assert fresh.main(["--root", str(tmp_path), "--today", "2026-12-12", "--max-age-days", "10"]) == 0
    assert fresh.main(["--root", str(tmp_path), "--today", "2026-12-12", "--max-age-days", "9"]) == 1


def test_missing_or_bad_date_fails(tmp_path):
    _bench(tmp_path, "nodate", {"x": 1})
    assert fresh.main(["--root", str(tmp_path), "--today", "2026-12-12"]) == 1
    _bench(tmp_path, "bad", {"date": "yesterday"})
    assert fresh.main(["--root", str(tmp_path), "--today", "2026-12-12"]) == 1


def test_empty_root_fails(tmp_path):
    assert fresh.main(["--root", str(tmp_path), "--today", "2026-12-12"]) == 1


def test_repository_results_all_have_a_date():
    rows, _ = fresh.check(Path(fresh.__file__).resolve().parent, __import__("datetime").date(2026, 12, 12), 10 ** 6)
    assert len(rows) == 4 and all(r[1] is not None for r in rows)
