"""python bench/learn/live.py --out FILE [--per-store 20]    learned extraction on live shops

The truth is each shop's own public /products.json; the tool reads the product pages. Two
products are the examples, the rest are the test. robots.txt applies as in any run, with 5 s
between requests. Only counts are written, no page content. A shop whose examples cannot be
learned, or whose pages cannot be read, is reported as such, not dropped.

With --cache DIR the pages are kept there; `compare.py --shops DIR` reads the same pages with another tool.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import gzip
import hashlib
import json
import pathlib
import sys
import types
import unicodedata

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from ww_scraper.crawler import PoliteCrawler  # noqa: E402
from ww_scraper.learn import LearnError, extract, learn  # noqa: E402

STORES = ("www.allbirds.com", "www.deathwishcoffee.com", "www.brooklinen.com", "kith.com", "www.chubbiesshorts.com",
          "www.tentree.com", "www.beardbrand.com", "www.ruggable.com", "colourpop.com", "www.taylorstitch.com",
          "www.hauslabs.com", "www.pipsnacks.com", "www.rothys.com", "bombas.com", "ridge.com", "goodr.com",
          "magicspoon.com", "www.tecovas.com", "www.manduka.com", "www.huel.com", "tattly.com", "www.cuyana.com")


class Pages:
    """Fetches once: with --cache DIR a second scoring reads the pages from disk."""

    def __init__(self, crawler, folder):
        self.crawler, self.folder = crawler, folder

    def fetch(self, url, **kw):
        path = self.folder and self.folder / (hashlib.sha256(url.encode()).hexdigest() + ".json.gz")
        if path and path.exists():
            page = json.loads(gzip.decompress(path.read_bytes()))
            if page["ok"]:
                return types.SimpleNamespace(**page)
        r = self.crawler.fetch(url, **kw)
        if not r.ok:
            return r
        page = {"ok": r.ok, "error": r.error, "status": r.status, "is_html": r.is_html,
                "final_url": r.final_url, "body": r.text()}
        if path:
            path.write_bytes(gzip.compress(json.dumps(page).encode()))
        return types.SimpleNamespace(**page)


def list_of(crawler, host):
    return crawler.fetch(f"https://{host}/products.json?limit=250", accept_types=None, max_bytes=30_000_000)


def priced(res) -> list:
    """The products with one price, so the truth does not depend on which variant the page opens with."""
    return [p for p in json.loads(res.body)["products"] if p.get("variants") and len({v["price"] for v in p["variants"]}) == 1
            and float(p["variants"][0]["price"]) > 0]


def pages_of(crawler, host, products) -> tuple:
    """([(url, html, truth)], why the others could not be read -> how many)"""
    pages, unread = [], collections.Counter()
    for p in products:
        r = crawler.fetch(f"https://{host}/products/{p['handle']}")
        if not (r.ok and r.is_html):
            unread[(r.error or f"HTTP {r.status}")[:80]] += 1
        else:
            pages.append((r.final_url, r.body, {"title": p["title"], "price": float(p["variants"][0]["price"])}))
    return pages, unread


def plain(text: str) -> str:
    """Case, blanks and the form of a character do not matter: a tool may write TM for \u2122."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def count(read, pages, name="") -> dict:
    """What read(url, html) -> {field: value} gives, against the truth."""
    c = {"values": 0, "right": 0, "wrong": 0, "missing": 0}
    for url, html, truth in pages:
        got = read(url, html)
        for f, want in truth.items():
            have = got.get(f)
            c["values"] += 1
            ok = have is not None and (abs(have - want) < 0.005 if f == "price" else plain(have) == plain(want))
            c["missing" if have is None else "right" if ok else "wrong"] += 1
            if not ok:
                print("   ", name, url, f, "got", repr(have), "want", repr(want), file=sys.stderr)
    return c


def saved(folder) -> dict:
    """{shop: [(url, html, truth)]} from the pages that --cache kept, of shops with two examples and a page to test."""
    nothing = types.SimpleNamespace(fetch=lambda url, **kw: types.SimpleNamespace(ok=False, error="not kept", status=0))
    crawler, out = Pages(nothing, folder), {}
    for host in STORES:
        res = list_of(crawler, host)
        pages = pages_of(crawler, host, priced(res))[0] if res.ok else []
        if len(pages) > 2:
            out[host] = pages
    return out


def store(crawler, host, per_store):
    row = {"store": host}
    res = list_of(crawler, host)
    if not res.ok:
        return dict(row, skipped=res.error or f"HTTP {res.status}")
    try:
        products = priced(res)
    except (ValueError, KeyError):
        return dict(row, skipped="products.json is not readable")
    step = max(1, len(products) // (per_store + 2))
    picked = products[::step][:per_store + 2]
    pages, unread = pages_of(crawler, host, picked)
    if unread:
        row["unread"] = dict(unread)
    if len(pages) < 5:
        return dict(row, skipped=f"only {len(pages)} of {len(picked)} product pages could be read")
    try:
        recipe = learn(pages[:2])
    except LearnError as e:
        return dict(row, skipped=f"not learned: {e}")
    for strict in (1, 2):
        row[f"minSignals{strict}"] = count(lambda url, html: extract(recipe, html, url, strict)["fields"], pages[2:], host)
    return row


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-store", type=int, default=20)
    ap.add_argument("--stores", default=",".join(STORES))
    ap.add_argument("--cache", type=pathlib.Path, default=None, help="keep the pages here (outside the repository)")
    # the shops share one platform, which counts requests over all of them
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between requests")
    a = ap.parse_args()
    if a.cache:
        a.cache.mkdir(parents=True, exist_ok=True)
    crawler = Pages(PoliteCrawler(min_interval=a.interval, max_retries=1), a.cache)
    rows = []
    for host in a.stores.split(","):
        rows.append(store(crawler, host, a.per_store))
        print(json.dumps(rows[-1]), flush=True)
    out = {"date": datetime.date.today().isoformat(), "stores": rows}
    for key in ("minSignals1", "minSignals2"):
        done = [r[key] for r in rows if key in r]
        out[key] = {k: sum(d[k] for d in done) for k in ("values", "right", "wrong", "missing")}
        print(key, out[key])
    pathlib.Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
