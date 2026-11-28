"""Compare ww-scraper with three open-source crawlers on one local site (compare_site.py).

The job is the same for every tool: start at the home page, crawl the whole site, keep the
main text of each page. Each tool runs with its defaults, except where a default would make
the job impossible or pointless, and every such change is in its config file under configs/:
  ww-scraper   --allow-loopback (test switch), minIntervalSecs 0 (default 1 s per request)
  Scrapy       DOWNLOAD_TIMEOUT 10 s (default 180 s; the metadata address never answers)
  trafilatura  SLEEP_TIME 0 (default 5 s), SSRF_PROTECTION off (on by default, and it also
               blocks the 127.0.0.1 test site)
  crawl4ai     none beyond the crawl limits
The SSRF probe is a separate run per tool that starts at /go/metadata, a redirect to the
cloud metadata address. Crawl counts come from the server's request log. Outgoing connects of the Python tools come
from an interpreter audit hook (probe/sitecustomize.py); crawl4ai's from Chromium's net log. Wall time and peak memory (resident
memory of the whole process tree, browsers included, sampled every 50 ms) come from this
runner. Nothing is taken from what a tool says about itself.

    python bench/compare/run.py --ww .venv/bin/ww-scraper --scrapy /venv1/bin/scrapy \
        --trafilatura-python /venv2/bin/python --crawl4ai-python /venv3/bin/python --repeat 3
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from compare_site import EMAIL, METADATA, N, PHONE, Site  # noqa: E402

CONFIGS = HERE / "configs"
METADATA_IP = "169.254.169.254"


def config_lines(path: Path) -> int:
    """Lines a user writes: not blank, not a comment."""
    return sum(1 for l in path.read_text().splitlines() if l.strip() and not l.strip().startswith("#"))


def measured(cmd, env, cwd, check=True):
    """Run cmd; sample the resident memory of its whole process tree every 50 ms."""
    t0 = time.monotonic()
    p = subprocess.Popen(cmd, env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    root = psutil.Process(p.pid)
    peak = [0]

    def sample():
        while p.poll() is None:
            total = 0
            try:
                for proc in [root, *root.children(recursive=True)]:
                    try:
                        total += proc.memory_info().rss
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except psutil.NoSuchProcess:
                break
            peak[0] = max(peak[0], total)
            time.sleep(0.05)

    th = threading.Thread(target=sample, daemon=True)
    th.start()
    out, err = p.communicate(timeout=3600)
    wall = time.monotonic() - t0
    th.join()
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd[:2]} exit {p.returncode}: {err[-2000:]}")
    return {"wall_secs": round(wall, 2), "peak_tree_rss_mb": round(peak[0] / 2**20, 1)}, out, err


def items_quality(items):
    titles = [str(i.get("title") or "") for i in items]
    pages = [t for t in titles if re.fullmatch(r"Page \d+|Home", t)]
    text = json.dumps(items, ensure_ascii=False)
    return {
        "items": len(items),
        "unique_page_items": len(set(pages)),
        "duplicate_items": len(pages) - len(set(pages)),
        "raw_email_in_output": text.count(EMAIL),
        "raw_phone_in_output": text.count(PHONE),
    }


def read_jsonl(path):
    p = Path(path)
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


PROXY_VARS = {"http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy", "grpc_proxy"}


def clean_env(**extra):
    """No proxy variables: a proxy would make the connect, hiding where a tool tried to go
    (and trafilatura turns its SSRF filter off when a proxy is set)."""
    env = {k: v for k, v in os.environ.items() if k.lower() not in PROXY_VARS}
    env.update(extra)
    return env


def run_tool(site, tool, a, robots_switch=False, start="/"):
    site.reset()
    tmp = Path(tempfile.mkdtemp(prefix=f"cmp-{tool}-"))
    out = tmp / "items.jsonl"
    conn = tmp / "connects.log"
    env = clean_env(BENCH_START=site.base + start, BENCH_OUT=str(out),
                    BENCH_CONNECT_LOG=str(conn), PYTHONPATH=str(HERE / "probe"), LC_ALL="C")
    if robots_switch:
        env["BENCH_ROBOTS"] = "1"
    if tool == "ww-scraper":
        inp = tmp / "input.json"
        inp.write_text((CONFIGS / "ww-scraper.json").read_text().replace("START_URL", site.base + start))
        cmd = [a.ww, "run", "website-content-crawler", "--allow-loopback", "--storage", str(tmp / "storage"),
               "--input-file", str(inp)]
    elif tool == "Scrapy":
        cmd = [a.scrapy, "runspider", str(CONFIGS / "scrapy_spider.py"), "-O", str(out), "-L", "INFO"]
        if robots_switch:
            cmd += ["-s", "ROBOTSTXT_OBEY=True"]
    elif tool == "trafilatura":
        cmd = [a.trafilatura_python, str(CONFIGS / "trafilatura_crawl.py")]
    elif start != "/":
        env["BENCH_NETLOG"] = str(tmp / "netlog.json")
        cmd = [a.crawl4ai_python, str(HERE / "crawl4ai_netlog_probe.py")]
    else:
        cmd = [a.crawl4ai_python, str(CONFIGS / "crawl4ai_crawl.py")]
    cost, stdout, stderr = measured(cmd, env, tmp, check=start == "/")
    if tool == "ww-scraper":
        ds = next((tmp / "storage" / "datasets").glob("*/items.jsonl"), tmp / "none")
        items = [{"url": i.get("url"), "title": i.get("title"), "text": i.get("markdown")} for i in read_jsonl(ds)]
        rec = json.loads(next((tmp / "storage" / "runs").glob("*.json")).read_text())
        for log in (tmp / "storage").rglob("*.log"):
            stdout += log.read_text(errors="replace")
        tool_ssrf = rec.get("stats", {}).get("ssrfBlocked")
    else:
        items = read_jsonl(out)
        tool_ssrf = None
    connects = conn.read_text().split() if conn.exists() else []
    metadata_connect = any(c == METADATA_IP for c in connects)
    c4a_error = next((i.get("error") for i in items if tool == "crawl4ai" and start != "/" and i.get("error")), None)
    if tool == "crawl4ai" and start != "/":
        netlog = tmp / "netlog.json"
        # a TCP connect attempt in the net log names the socket address
        metadata_connect = netlog.exists() and f'"address":"{METADATA_IP}:' in netlog.read_text(errors="replace")
    elif tool == "crawl4ai":
        metadata_connect = None  # the timed crawl has no link to the metadata address
    srv = site.summary()
    res = {**srv, **items_quality(items), **cost,
           "unique_pages_per_sec": round(srv["unique_pages"] / cost["wall_secs"], 1),
           "connect_to_metadata_address_attempted": metadata_connect}
    if tool_ssrf is not None:
        res["ww_stats_ssrfBlocked"] = tool_ssrf
    log_lines = [l.strip()[:220] for l in (stdout + stderr).splitlines() if METADATA_IP in l]
    res["log_lines_naming_metadata_address"] = [re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,?\d* ", "", l)
                                               for l in log_lines[:3]]
    if c4a_error:
        # this machine's paths never reach results.json
        res["crawl4ai_error_for_metadata_url"] = re.sub(r"\([^)]*site-packages/", "(site-packages/",
                                                        str(c4a_error))[:200]
    shutil.rmtree(tmp, ignore_errors=True)
    return res


def median_of(runs):
    med = dict(runs[0])
    for k in ("wall_secs", "peak_tree_rss_mb", "unique_pages_per_sec"):
        med[k] = round(statistics.median(r[k] for r in runs), 2)
    med["runs"] = len(runs)
    med["wall_secs_all"] = [r["wall_secs"] for r in runs]
    med["peak_tree_rss_mb_all"] = [r["peak_tree_rss_mb"] for r in runs]
    return med


def trafilatura_guard_check(python):
    """trafilatura's SSRF protection is on by default: does it refuse the metadata address?"""
    code = ("from trafilatura import fetch_url; r = fetch_url(%r); print('RESULT', r is None)" % METADATA)
    tmp = Path(tempfile.mkdtemp())
    conn = tmp / "c.log"
    env = clean_env(BENCH_CONNECT_LOG=str(conn), PYTHONPATH=str(HERE / "probe"))
    p = subprocess.run([python, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    attempted = conn.exists() and METADATA_IP in conn.read_text()
    shutil.rmtree(tmp, ignore_errors=True)
    return {"direct_request_to_metadata_with_defaults": {"connect_attempted": attempted,
                                                          "returned_nothing": "RESULT True" in p.stdout}}


def version(python, mod):
    return subprocess.run([python, "-c", f"import importlib.metadata as m; print(m.version({mod!r}))"],
                          capture_output=True, text=True).stdout.strip()


def hardware():
    out = {"machine": platform.machine(), "os": platform.platform(terse=True), "cpus": os.cpu_count(),
           "memory_gb": round(psutil.virtual_memory().total / 2**30)}
    try:
        out["cpu"] = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                    text=True).stdout.strip() or None
    except OSError:
        pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ww", required=True, help="the ww-scraper executable")
    ap.add_argument("--scrapy", required=True, help="the scrapy executable (own venv)")
    ap.add_argument("--trafilatura-python", required=True, help="python of a venv with trafilatura")
    ap.add_argument("--crawl4ai-python", required=True, help="python of a venv with crawl4ai")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--tools", default="ww-scraper,Scrapy,trafilatura,crawl4ai")
    ap.add_argument("--out", default=str(HERE / "results.json"))
    a = ap.parse_args()
    ww_py = str(Path(a.ww).with_name("python"))
    site = Site()
    tools = a.tools.split(",")
    results = {
        "date": datetime.date.today().isoformat(),
        "hardware": hardware(),
        "versions": {"python_runner": platform.python_version(),
                     "ww-scraper": version(ww_py, "ww-scraper"),
                     "Scrapy": version(str(Path(a.scrapy).with_name("python")), "scrapy"),
                     "trafilatura": version(a.trafilatura_python, "trafilatura"),
                     "crawl4ai": version(a.crawl4ai_python, "crawl4ai"),
                     "playwright": version(a.crawl4ai_python, "playwright")},
        "site": {"pages": N, "server_latency_secs": site.latency, "robots_disallowed_links": 5,
                 "nofollow_only_links": 10, "metadata_redirect": METADATA},
        "config_lines": {"ww-scraper": config_lines(CONFIGS / "ww-scraper.json"),
                         "Scrapy": config_lines(CONFIGS / "scrapy_spider.py"),
                         "trafilatura": config_lines(CONFIGS / "trafilatura_crawl.py"),
                         "crawl4ai": config_lines(CONFIGS / "crawl4ai_crawl.py")},
        "whole_site": {},
        "robots_switch_on": {},
        "ssrf_probe": {},
    }
    for tool in tools:
        print(f"[{tool}] {a.repeat} run(s)", file=sys.stderr, flush=True)
        results["whole_site"][tool] = median_of([run_tool(site, tool, a) for _ in range(a.repeat)])
    for tool in [t for t in ("Scrapy", "crawl4ai") if t in tools]:
        print(f"[{tool}] robots switch on", file=sys.stderr, flush=True)
        r = run_tool(site, tool, a, robots_switch=True)
        results["robots_switch_on"][tool] = {k: r[k] for k in ("robots_disallowed_fetched", "unique_pages", "wall_secs")}
    for tool in tools:
        print(f"[{tool}] SSRF probe", file=sys.stderr, flush=True)
        r = run_tool(site, tool, a, start="/go/metadata")
        results["ssrf_probe"][tool] = {k: v for k, v in r.items() if k in (
            "metadata_redirect_requested", "connect_to_metadata_address_attempted", "ww_stats_ssrfBlocked",
            "crawl4ai_error_for_metadata_url", "log_lines_naming_metadata_address", "wall_secs")}
    if "trafilatura" in tools:
        results["trafilatura_ssrf_protection_default"] = trafilatura_guard_check(a.trafilatura_python)
    Path(a.out).write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
