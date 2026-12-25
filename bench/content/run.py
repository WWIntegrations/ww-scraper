"""The main content of real pages, against what people marked as the content of these pages.

Two public sets, read from the archives as downloaded (README.md has the addresses); nothing of them is unpacked:

  --wcxb FILE       2,008 pages of seven kinds. Measured as the set measures: words of the text against words of the
                    answer, precision, recall and F1 per page, and the mean over the pages.
  --articles FILE   181 news articles and blog posts. Measured as the set measures: runs of four words, all pages
                    together.

    python bench/content/run.py --wcxb wcxb.tar.gz --articles articles.tar.gz --json bench/content/results.json
    python bench/content/run.py --wcxb wcxb.tar.gz --code /path/to/another/version

Every version reads a page as its actors do; since 2.0 that is with the text a page hides from its visitors kept apart.
The Markdown is compared as the text a reader sees: without the addresses of its links, its pictures and its backslashes.
Pages that are articles are measured twice: their content, and their text alone, which the actor `articles` stores.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import gzip
import hashlib
import inspect
import json
import multiprocessing
import re
import sys
import tarfile
import time
from pathlib import Path

WORDS = re.compile(r"\w+")
IMAGE = re.compile(r"!\[[^\[\]\n]*\]\((?:[^()\s]|\([^()\s]*\))*\)")
TARGET = re.compile(r"\]\((?:[^()\s]|\([^()\s]*\))*\)")
ESCAPE = re.compile(r"\\(?=[\\`*_{}\[\]()#+.!|>-])")
ALONE = "article, its text alone"


def shown(markdown: str) -> str:
    return ESCAPE.sub("", TARGET.sub("]", IMAGE.sub(" ", markdown)))


def f1(p: float, r: float) -> float:
    return 2 * p * r / (p + r) if p + r else 0.0


def of_words(text: str, answer: str) -> tuple:
    """(precision, recall, F1) of the words of a page, each as often as it is there."""
    have, want = (collections.Counter(WORDS.findall(t.lower())) for t in (text, answer))
    if not have or not want:
        return (1.0, 1.0, 1.0) if not have and not want else (0.0, 0.0, 0.0)
    same = sum((have & want).values())
    p, r = same / sum(have.values()), same / sum(want.values())
    return p, r, f1(p, r)


def of_runs(text: str, answer: str) -> tuple:
    """(right, too much, missing) of the runs of four words of a page, as shares that add up to one."""
    def runs(t):
        words = WORDS.findall(t)
        return collections.Counter(tuple(words[i:i + 4]) for i in range(max(1, len(words) - 3)) if words)
    have, want = runs(text), runs(answer)
    parts = sum((have & want).values()), sum((have - want).values()), sum((want - have).values())
    return tuple(x / max(1, sum(parts)) for x in parts)


def files(archive: Path, wanted) -> dict:
    """path without the folder of the archive -> bytes, of the files that `wanted` accepts."""
    out = {}
    with tarfile.open(archive) as tar:
        for member in tar:
            path = member.name.partition("/")[2]
            if member.isfile() and wanted(path):
                out[path] = tar.extractfile(member).read()
    return out


def about(archive: Path) -> dict:
    with tarfile.open(archive) as tar:
        tar.next()
        commit = tar.pax_headers.get("comment", "")
    return {"commit": commit, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}


def begin(code: str) -> None:
    sys.path.insert(0, code)


def read(task: tuple) -> tuple:
    """(kind -> how well the text of a page does, seconds to get its content), by the version in `code`."""
    kind, page, url, answer, measure = task
    from ww_scraper.extract import parse_html
    known = inspect.signature(parse_html).parameters
    apart = {"hidden": True} if "hidden" in known else {}
    html, url = gzip.decompress(page).decode("utf-8", "replace"), url or "https://example.com/"
    began = time.process_time()
    markdown = parse_html(html, url, **apart).markdown
    secs = time.process_time() - began
    rows = {kind: measure(shown(markdown), answer)}
    if kind == "article" and "article" in known:
        rows[ALONE] = measure(shown(parse_html(html, url, article=True, **apart).article or markdown), answer)
    return rows, secs


def pages_of(archive: Path, split: str) -> list:
    """The pages of a part of the first set, or of the second, as read() takes them."""
    if split:
        have = files(archive, lambda p: p.startswith((f"{split}/html/", f"{split}/ground-truth/")))
        out = []
        for path in sorted(p for p in have if p.startswith(f"{split}/ground-truth/")):
            data = json.loads(have[path])
            kind = data["_internal"]["page_type"]["primary"]
            out.append(({"category": "collection"}.get(kind, kind), have[f"{split}/html/{Path(path).stem}.html.gz"],
                        data.get("url"), data["ground_truth"].get("main_content") or "", of_words))
        return out
    have = files(archive, lambda p: p == "ground-truth.json" or p.startswith("html/"))
    return [("article", have[f"html/{key}.html.gz"], data.get("url"), data.get("articleBody") or "", of_runs)
            for key, data in sorted(json.loads(have["ground-truth.json"]).items())]


def mean(rows: list) -> dict:
    """Of pages: the mean of each."""
    return {"pages": len(rows), **{name: round(sum(row[i] for row in rows) / len(rows), 3)
                                   for i, name in enumerate(("precision", "recall", "f1"))}}


def together(rows: list) -> dict:
    """Of all pages as one."""
    right, extra, missing = (sum(row[i] for row in rows) for i in range(3))
    p, r = right / (right + extra), right / (right + missing)
    return {"pages": len(rows), "precision": round(p, 3), "recall": round(r, 3), "f1": round(f1(p, r), 3)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--wcxb", type=Path)
    ap.add_argument("--split", choices=("dev", "test", "both"), default="both")
    ap.add_argument("--articles", type=Path)
    ap.add_argument("--code", type=Path, default=Path(__file__).resolve().parents[2], help="folder of the version to measure")
    ap.add_argument("--json", type=Path, help="put the numbers in this file, under the version they belong to")
    a = ap.parse_args()
    if not (a.wcxb or a.articles):
        ap.error("give --wcxb, --articles or both")
    begin(str(a.code))
    from ww_scraper import __version__ as version
    parts = [(f"wcxb {split}", a.wcxb, split) for split in (("dev", "test") if a.split == "both" else (a.split,)) if a.wcxb]
    parts += [("articles", a.articles, "")] if a.articles else []
    got, secs, many = {}, 0.0, 0
    with multiprocessing.Pool(initializer=begin, initargs=(str(a.code),)) as pool:
        for name, archive, split in parts:
            rows = collections.defaultdict(list)
            for row, took in pool.imap(read, pages_of(archive, split), chunksize=8):
                secs, many = secs + took, many + 1
                for kind, values in row.items():
                    rows[kind].append(values)
                    if split and kind != ALONE:
                        rows["all"].append(values)
            got[name] = {kind if split or kind == ALONE else "all": (mean if split else together)(part)
                         for kind, part in sorted(rows.items(), key=lambda kv: (kv[0] != "all", -len(kv[1]), kv[0]))}
    for name, part in got.items():
        for kind, row in part.items():
            print(f"{name if kind == 'all' else '':11} {kind:24}{row['pages']:6}  F1 {row['f1']:.3f}  "
                  f"precision {row['precision']:.3f}  recall {row['recall']:.3f}")
    print(f"ww-scraper {version}, {1000 * secs / many:.1f} ms of CPU time per page")
    if a.json:
        kept = json.loads(a.json.read_text()) if a.json.exists() else {"versions": {}}
        sets = {name: about(path) for name, path in (("wcxb", a.wcxb), ("articles", a.articles)) if path}
        kept["versions"][version] = {**kept["versions"].get(version, {}), **got}
        kept = {"date": datetime.date.today().isoformat(), "sets": {**kept.get("sets", {}), **sets}, "versions": kept["versions"]}
        a.json.write_text(json.dumps(kept, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
