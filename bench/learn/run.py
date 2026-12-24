"""python bench/learn/run.py [--dev] [--json FILE]   score the learner on changed layouts"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
from pages import DEV, HELD_OUT, dataset  # noqa: E402

LEARN_SEED, TEST_SEED = 7, 11


def same(got, want):
    if isinstance(want, float):
        return isinstance(got, (int, float)) and abs(got - want) < 0.005
    return got == want


def score(tool, changes, n=50, examples=2):
    """tool(examples) -> function(url, html) -> {field: value or None}"""
    rows = {}
    for change in changes:
        c = {"values": 0, "right": 0, "wrong": 0, "missing": 0, "rightlyEmpty": 0}
        for kind in ("shop", "article"):
            read = tool(dataset(kind, "same", examples, LEARN_SEED))
            for url, html, truth in dataset(kind, change, n, TEST_SEED):
                got = read(url, html)
                for f, want in truth.items():
                    c["values"] += 1
                    have = got.get(f)
                    if have is None:
                        c["missing" if want is not None else "rightlyEmpty"] += 1
                    else:
                        c["right" if want is not None and same(have, want) else "wrong"] += 1
                        if "-v" in sys.argv and not (want is not None and same(have, want)):
                            print("  WRONG", change, url, f, repr(have), "want", repr(want))
        rows[change] = c
    return rows


def total(rows):
    t = {k: sum(r[k] for r in rows.values()) for k in next(iter(rows.values()))}
    present = t["values"] - t["rightlyEmpty"]
    t["wrongPer1000"] = round(1000 * t["wrong"] / t["values"], 2)
    t["foundShare"] = round(t["right"] / present, 4) if present else None
    return t


def ww(examples, min_signals=1):
    from ww_scraper.learn import extract, learn
    recipe = learn(examples)
    return lambda url, html: extract(recipe, html, url, min_signals)["fields"]


def show(title, rows):
    print(f"\n{title}\n{'change':24s}{'values':>8s}{'right':>8s}{'wrong':>8s}{'missing':>9s}{'empty ok':>10s}")
    for name, r in [*rows.items(), ("total", total(rows))]:
        print(f"{name:24s}{r['values']:8d}{r['right']:8d}{r['wrong']:8d}{r['missing']:9d}{r['rightlyEmpty']:10d}")
    t = total(rows)
    print(f"wrong per 1,000: {t['wrongPer1000']}   found: {t['foundShare']:.1%}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", action="store_true", help="only the DEV changes")
    ap.add_argument("--json", default=None)
    ap.add_argument("-v", action="store_true", help="print wrong values")
    a = ap.parse_args()
    out = {"date": datetime.date.today().isoformat(), "rows": {}}
    for name, changes in (("dev", DEV),) if a.dev else (("dev", DEV), ("heldOut", HELD_OUT)):
        t0 = time.perf_counter()
        rows = score(ww, changes)
        ms = (time.perf_counter() - t0) * 1000 / (len(changes) * 100)
        show(name, rows)
        out["rows"][name] = {"changes": rows, "total": total(rows), "msPerPage": round(ms, 2)}
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(out, indent=1) + "\n")
