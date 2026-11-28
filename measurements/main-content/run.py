"""Main-content extraction against known answers.

Runs ww-scraper's extractor (parse_html(...).markdown, what website-content-crawler saves)
on the corpus in corpus.py and scores each page by words:

  recall     share of the article's words that came out
  precision  share of the output's words that belong to the article
  noise      boilerplate words that came out, per page

Words are lower-cased runs of letters; link targets in the Markdown are not counted. With
--trafilatura PYTHON it also runs trafilatura (an open-source extractor) in that
interpreter on the same pages, with its defaults and comments off.

    python measurements/main-content/run.py [--per-layout 25] [--json FILE] [--trafilatura PY]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE))

from corpus import BOILER_WORDS, LAYOUTS, corpus  # noqa: E402
from ww_scraper import __version__  # noqa: E402
from ww_scraper.extract import parse_html  # noqa: E402

_WORD = re.compile(r"[a-z]+")
_BOILER = set(BOILER_WORDS)

TRAF = r"""
import json, sys, trafilatura
pages = json.load(open(sys.argv[1]))
out = [trafilatura.extract(p, include_comments=False, include_links=False) or "" for p in pages]
json.dump(out, open(sys.argv[2], "w"))
"""


def words(text: str) -> Counter:
    text = re.sub(r"\]\([^)]*\)", "]", text)
    return Counter(_WORD.findall(text.lower()))


def score(gold: str, got: str) -> dict:
    g, o = words(gold), words(got)
    hit = sum((g & o).values())
    return {"gold": sum(g.values()), "out": sum(o.values()), "hit": hit,
            "noise": sum(n for w, n in o.items() if w in _BOILER)}


def table(rows):
    agg = defaultdict(lambda: Counter())
    for r in rows:
        for k in ("gold", "out", "hit", "noise"):
            agg[r["layout"]][k] += r[k]
        agg[r["layout"]]["pages"] += 1
    out = {}
    for layout in LAYOUTS + ["all"]:
        a = sum(agg.values(), Counter()) if layout == "all" else agg[layout]
        if not a["pages"]:
            continue
        rec = a["hit"] / a["gold"] if a["gold"] else 0.0
        prec = a["hit"] / a["out"] if a["out"] else 0.0
        out[layout] = {"pages": a["pages"], "recall": round(rec, 4), "precision": round(prec, 4),
                       "f1": round(2 * rec * prec / (rec + prec), 4) if rec + prec else 0.0,
                       "noisePerPage": round(a["noise"] / a["pages"], 1)}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-layout", type=int, default=25)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--json", default=None)
    ap.add_argument("--trafilatura", default=None, metavar="PYTHON")
    a = ap.parse_args()
    pages = list(corpus(a.per_layout, a.seed))

    ww = [dict(layout=p["layout"], **score(p["gold"], parse_html(p["html"], "https://example.org/a").markdown))
          for p in pages]
    results = {"ww-scraper " + __version__: table(ww)}

    if a.trafilatura:
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d, "in.json"), Path(d, "out.json")
            src.write_text(json.dumps([p["html"] for p in pages]))
            subprocess.run([a.trafilatura, "-I", "-c", TRAF, str(src), str(dst)], check=True,
                           capture_output=True)
            texts = json.loads(dst.read_text())
        ver = subprocess.run([a.trafilatura, "-I", "-c", "import trafilatura;print(trafilatura.__version__)"],
                             capture_output=True, text=True).stdout.strip()
        tr = [dict(layout=p["layout"], **score(p["gold"], t)) for p, t in zip(pages, texts)]
        results["trafilatura " + ver] = table(tr)

    names = list(results)
    print(f"{'layout':14s}" + "".join(f"{n:>34s}" for n in names))
    print(f"{'':14s}" + "".join(f"{'recall  precision  noise/page':>34s}" for _ in names))
    for layout in LAYOUTS + ["all"]:
        cells = []
        for n in names:
            r = results[n][layout]
            cells.append(f"{r['recall']:>10.1%} {r['precision']:>10.1%} {r['noisePerPage']:>11.1f}")
        print(f"{layout:14s}" + "".join(f"{c:>34s}" for c in cells))
    if a.json:
        Path(a.json).write_text(json.dumps({"perLayout": a.per_layout, "seed": a.seed, "results": results},
                                           indent=2) + "\n")


if __name__ == "__main__":
    main()
