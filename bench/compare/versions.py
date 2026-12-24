"""Versions of ww-scraper by turns on the site of this benchmark: is the new one slower, does it need
more memory, does it ask the server for more?

    python bench/compare/versions.py --repeat 9 1.1.0=/tmp/ww-1.1/bin/ww-scraper 2.0.0=.venv/bin/ww-scraper \
        --scrapy /tmp/scrapy/bin/scrapy

By turns, because a laptop is not equally fast all the time: all get the same share of its good and bad
moments. Wall time from this script, CPU time and peak memory from the operating system (os.wait4),
everything else from the log of the server. Needs no package besides ww-scraper itself, and Scrapy when it
is to take part, with the spider of run.py.
Which version it was, the server is told as well: `python -m ww_scraper` runs the code of the folder it is started
in, and two versions with the very same numbers were once the same code.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from compare_site import N, Site  # noqa: E402


def crawl(site, tool: str, folder: str) -> tuple:
    """(the version that asked, its numbers)"""
    site.reset()
    storage = Path(tempfile.mkdtemp(dir=folder))
    if Path(tool).name == "scrapy":
        command = [tool, "runspider", str(HERE / "configs" / "scrapy_spider.py"), "-O", str(storage / "items.jsonl"),
                   "-L", "INFO"]
    else:
        given = storage.with_suffix(".json")
        given.write_text((HERE / "configs" / "ww-scraper.json").read_text().replace("START_URL", site.base + "/"))
        command = [tool, "run", "website-content-crawler", "--allow-loopback", "--storage", str(storage),
                   "--input-file", str(given)]
    direct = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    began = time.monotonic()
    process = subprocess.Popen(command, cwd=folder, env={**direct, "BENCH_START": site.base + "/"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _, status, used = os.wait4(process.pid, 0)
    wall = time.monotonic() - began
    process.returncode = os.waitstatus_to_exitcode(status)
    if process.returncode:
        raise SystemExit(f"{tool} ended with {process.returncode}")
    items = sum(1 for f in storage.rglob("items.jsonl") for _ in f.open())
    seen = site.summary()
    return site.agent.partition(" ")[0], {
            "wall_secs": round(wall, 3), "cpu_secs": round(used.ru_utime + used.ru_stime, 3),
            "peak_rss_mb": round(used.ru_maxrss / (2**20 if sys.platform == "darwin" else 2**10), 1),
            "items": items, "unique_pages": seen["unique_pages"], "page_downloads": seen["page_downloads"],
            "requests": seen["requests"], "robots_disallowed_fetched": seen["robots_disallowed_fetched"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__.partition("\n\n")[0])
    ap.add_argument("versions", nargs="+", metavar="NAME=PATH", help="a name and the ww-scraper executable")
    ap.add_argument("--scrapy", help="a scrapy executable, to take turns with them")
    ap.add_argument("--repeat", type=int, default=9)
    ap.add_argument("--out", default=str(HERE / "versions.json"))
    a = ap.parse_args()
    versions = {name: str(Path(path).absolute()) for name, path in (v.split("=", 1) for v in a.versions)}
    if a.scrapy:
        versions["Scrapy"] = str(Path(a.scrapy).absolute())
    site, runs, asked, load = Site(), {name: [] for name in versions}, {}, os.getloadavg()[0]
    with tempfile.TemporaryDirectory() as folder:
        for i in range(a.repeat):
            for name in list(versions)[::-1 if i % 2 else 1]:
                asked[name], numbers = crawl(site, versions[name], folder)
                runs[name].append(numbers)
            if len(set(asked.values())) < len(asked):
                raise SystemExit(f"these are not different versions: {asked}")
    out = {"date": datetime.date.today().isoformat(), "repeat": a.repeat, "pages": N,
           "machine": f"{platform.machine()}, {platform.platform(terse=True)}, Python {platform.python_version()}",
           "load_average": [round(load, 1), round(os.getloadavg()[0], 1)],
           "versions": {name: {"user_agent": asked[name]} | {k: statistics.median(r[k] for r in rows) for k in rows[0]}
                        | {f"{k}_all": sorted(r[k] for r in rows) for k in ("wall_secs", "page_downloads", "requests")}
                        for name, rows in runs.items()}}
    Path(a.out).write_text(json.dumps(out, indent=2) + "\n")
    for name, row in out["versions"].items():
        # which of 8 answers comes first decides whether a page is met under a second address before it is known
        secs, downloads, requests = (f"{min(every):g} to {max(every):g}" for every in (
            row["wall_secs_all"], row["page_downloads_all"], row["requests_all"]))
        print(f"{name}: {row['wall_secs']:.2f} s ({secs}), CPU {row['cpu_secs']:.2f} s, {row['peak_rss_mb']:.0f} MB, "
              f"{row['items']:.0f} items, {downloads} page downloads, {requests} requests")


if __name__ == "__main__":
    main()
