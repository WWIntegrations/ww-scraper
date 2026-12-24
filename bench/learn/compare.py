"""python bench/learn/compare.py [--shops DIR] [--json FILE]    other tools on the same pages

Needs autoscraper, scrapling and beautifulsoup4 4.11.2 (AutoScraper finds nothing with a current
one) in the interpreter that runs it; they are not dependencies of ww-scraper. Each tool is used the
way its own documentation shows:

- AutoScraper learns from the same two example pages (`build` with `wanted_dict`, the second
  with `update=True`) and reads with `get_result_exact`. It returns lists, so it is scored
  twice: taking the first value, and taking a value only when the list holds one.
- Scrapling does not learn from values. It gets CSS selectors written by hand for the base
  layout, saves the elements (`auto_save`) and finds them again (`adaptive`) with the default
  threshold when the selector matches nothing. That is more help than the other two get.

The generated pages were written by the author of ww-scraper. Read the result as "what happens on
these changes", not as a ranking of the tools.

With --shops DIR the pages are those of real shops that `live.py --cache DIR` kept, and nothing is
asked for on the network. Scrapling is not in it: nobody wrote selectors for these shops.
"""
from __future__ import annotations

import argparse
import datetime
import importlib.metadata
import json
import logging
import pathlib
import tempfile

from pages import DEV, HELD_OUT, SHOP_FIELDS, money
from run import score, show, total, ww

SELECTORS = {
    "shop": {"name": "h1.title", "price": "p.pricing span.price", "sku": "dd.sku", "brand": "dd.brand", "stock": "dd.stock"},
    "article": {"headline": "h1.headline", "author": "div.meta span.byline", "date": "time.date", "section": "a.section"},
}


def value(field, text):
    """Text -> the type the truth has. The number reading is ours for every tool."""
    from ww_scraper.learn import parse_number
    text = " ".join(str(text).split())
    return parse_number(text) if field == "price" else text or None


def dollars(v):
    """The ways a shop writes a price: AutoScraper looks for the text of the example."""
    return [form.format(v) for form in ("${:.2f}", "{:.2f}", "${:.2f} USD") + (("${:.0f}", "{:.0f}") if v == int(v) else ())]


def mend_parser():
    """beautifulsoup4 4.11.2, which AutoScraper needs, raises on an attribute with a name such as "{%x"."""
    from bs4.builder._lxml import LXMLTreeBuilderForXML as Builder
    split = Builder._getNsTag
    Builder._getNsTag = lambda self, name: split(self, name) if name[0] != "{" or "}" in name else (None, name)


def autoscraper(only_if_one, spellings=lambda v: [money(v)]):
    from autoscraper import AutoScraper

    def tool(examples):
        s = AutoScraper()
        for i, (url, html, truth) in enumerate(examples):
            wanted = {f: spellings(v) if f == "price" else [v] for f, v in truth.items()}
            s.build(url=url, html=html, wanted_dict=wanted, update=i > 0)

        def read(url, html):
            got = s.get_result_exact(url=url, html=html, group_by_alias=True)
            out = {}
            for field, texts in got.items():
                found = list(dict.fromkeys(v for v in (value(field, t) for t in texts) if v is not None))
                if found and (len(found) == 1 or not only_if_one):
                    out[field] = found[0]
            return out
        return read
    return tool


def scrapling(folder):
    from scrapling import Selector
    counter = iter(range(10 ** 9))

    def tool(examples):
        kind = "shop" if set(examples[0][2]) == set(SHOP_FIELDS) else "article"
        store = {"storage_file": str(folder / f"{next(counter)}.db"), "url": f"https://{kind}.test"}

        def page(url, html):
            return Selector(html, url=url, adaptive=True, storage_args=store)
        for url, html, _ in examples:
            for css in SELECTORS[kind].values():
                page(url, html).css(css, auto_save=True)

        def read(url, html):
            p, out = page(url, html), {}
            for field, css in SELECTORS[kind].items():
                found = p.css(css) or p.css(css, adaptive=True)
                if found:
                    out[field] = value(field, found[0].get_all_text(separator=" ", strip=True))
            return out
        return read
    return tool


def on_shops(folder) -> dict:
    """{tool: {shop: counts}, "total": counts}"""
    from live import count, saved
    from ww_scraper.learn import LearnError
    mend_parser()
    shops, out = saved(folder), {}
    for name, tool in (("ww-scraper", ww), ("ww-scraper, minSignals 2", lambda ex: ww(ex, 2)),
                       ("AutoScraper, first value", autoscraper(False, dollars)),
                       ("AutoScraper, only if one", autoscraper(True, dollars))):
        rows = {}
        for shop, pages in shops.items():
            try:
                rows[shop] = count(tool(pages[:2]), pages[2:], f"{name}: {shop}")
            except LearnError as e:                     # the user is told so, and has no value
                many = 2 * len(pages[2:])
                rows[shop] = {"values": many, "right": 0, "wrong": 0, "missing": many,
                              "refused": str(e).partition(" is not on ")[0]}
        total = {k: sum(r[k] for r in rows.values()) for k in ("values", "right", "wrong", "missing")}
        out[name] = {"shops": rows, "total": total}
        print(f"{name:28}{len(rows)} shops  {out[name]['total']}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=None)
    ap.add_argument("--shops", type=pathlib.Path, default=None, help="the folder that live.py --cache filled")
    a = ap.parse_args()
    logging.disable(logging.WARNING)
    versions = {n: importlib.metadata.version(n) for n in ("autoscraper", "scrapling", "beautifulsoup4")}
    out = {"date": datetime.date.today().isoformat(), "versions": versions, "tools": {}}
    if a.shops:
        out["tools"] = on_shops(a.shops)
        if a.json:
            pathlib.Path(a.json).write_text(json.dumps(out, indent=1) + "\n")
        raise SystemExit
    with tempfile.TemporaryDirectory() as tmp:
        for name, tool in (("ww-scraper", ww), ("ww-scraper, minSignals 2", lambda ex: ww(ex, 2)),
                           ("AutoScraper, first value", autoscraper(False)),
                           ("AutoScraper, only if one", autoscraper(True)),
                           ("Scrapling, selectors by hand", scrapling(pathlib.Path(tmp)))):
            out["tools"][name] = {}
            for part, changes in (("dev", DEV), ("heldOut", HELD_OUT)):
                rows = score(tool, changes)
                show(f"{name}: {part}", rows)
                out["tools"][name][part] = {"changes": rows, "total": total(rows)}
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(out, indent=1) + "\n")
