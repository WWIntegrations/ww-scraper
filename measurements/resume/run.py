"""Kill a crawl with SIGKILL halfway and resume it: what the dataset and the server show.

Serves bench/crawl's generated site (500 pages, each also linked as a print view, with
parameters in another order, with a trailing slash and through a redirecting old path; the
variants carry rel=canonical), starts `website-content-crawler` as a separate process, kills
it with SIGKILL once its request queue has handled --kill-after requests, then runs
`ww-scraper run --resume RUN_ID` and counts:

  items        dataset items after the resumed run, and how many are a page saved again
               (same page title, under the same or another URL)
  re-fetched   pages the server sent in both runs (fetched again after the resume)
  duplicates   canonical pages sent more than once over both runs

    python measurements/resume/run.py [--max-pages 120] [--kill-after 40] [--pythonpath DIR]

--pythonpath runs another copy of ww_scraper (an older checkout) for a before/after.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "bench" / "crawl"))
from bench_site import Site  # noqa: E402


def handled(st: Path) -> int:
    n = 0
    for f in (st / "request_queues").glob("*/requests.jsonl"):
        with open(f, encoding="utf-8") as fh:
            n += sum(1 for line in fh if '"op": "handled"' in line or '"op": "failed"' in line)
    return n


def items(st: Path, run_id: str) -> list:
    f = st / "datasets" / run_id / "items.jsonl"
    return [json.loads(line) for line in open(f, encoding="utf-8")] if f.exists() else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-pages", type=int, default=120)
    ap.add_argument("--kill-after", type=int, default=40)
    ap.add_argument("--pythonpath", default=str(ROOT))
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    site = Site(latency=0.005)
    env = dict(os.environ, PYTHONPATH=a.pythonpath)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    with tempfile.TemporaryDirectory() as d:
        st = Path(d) / "storage"
        inp = {"startUrls": [site.base + "/"], "maxPages": a.max_pages, "maxDepth": 20,
               "minIntervalSecs": 0.5}
        base = [sys.executable, "-m", "ww_scraper", "run", "website-content-crawler", "--allow-loopback",
                "--storage", str(st), "--quiet"]
        p = subprocess.Popen(base + ["--input", json.dumps(inp)], env=env, cwd=d,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 600
        while handled(st) < a.kill_after and p.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        p.send_signal(signal.SIGKILL)
        p.wait()
        run_id = next((st / "runs").glob("*.json")).stem
        first = list(site.served)
        before = len(items(st, run_id))
        site.reset()
        r = subprocess.run(base + ["--resume", run_id], env=env, cwd=d, capture_output=True, text=True)
        second = list(site.served)
        got = items(st, run_id)
        rec = json.loads((st / "runs" / f"{run_id}.json").read_text())
    pages = Counter(i.get("title") for i in got)
    served = Counter(first + second)
    out = {
        "maxPages": a.max_pages, "killedAfterHandled": a.kill_after,
        "itemsAtKill": before, "items": len(got), "itemsSavedAgain": sum(v - 1 for v in pages.values()),
        "pagesServedBeforeKill": len(first), "pagesServedAfterResume": len(second),
        "refetchedAfterResume": len(set(first) & set(second)),
        "canonicalPagesServedTwice": sum(1 for v in served.values() if v > 1),
        "status": rec.get("status"), "resumeExit": r.returncode,
    }
    print(json.dumps(out, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
