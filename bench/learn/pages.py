"""Generated shop and article pages for the learned-extraction benchmark.

A tool learns from pages in the BASE layout and is then tested on other records in a
changed layout. DEV changes may be looked at while writing the learner. HELD_OUT changes
were committed before the learner was written and are only run to report results; when a
held-out result leads to a code change, that change is named in README.md.

Pages are generated, so this is a regression test for known kinds of change, not a claim
about the web. Standard library only.
"""
from __future__ import annotations

import html
import json
import random

DEV = ("same", "renamed_classes", "extra_wrappers", "reordered", "no_jsonld", "label_reworded")
HELD_OUT = ("redesign", "redesign_no_jsonld", "stale_jsonld", "promo_same_class", "related_first",
            "ab_variant", "other_number_format", "missing_fields", "decoy_label", "swapped_classes",
            "split_price", "renamed_and_no_jsonld", "wrong_page_type")

ADJ = "Oak Steel Linen Copper Birch Amber Cobalt Walnut Slate Ivory Cedar Marble".split()
NOUN = "Lamp Chair Kettle Shelf Clock Basket Mirror Stool Vase Tray Bench Rug".split()
BRANDS = "Nordhem Falco Tessera Lumen Karst Orla Vento Brisk".split()
FIRST = "Anna Piotr Maria Jan Ewa Tomasz Lena Adam Zofia Marek".split()
LAST = "Nowak Lis Wrona Kowal Zima Mazur Sowa Bielak Duda Krol".split()
SECTIONS = "Economy Science Culture Travel Health Sport".split()
TOPICS = "harbour budget glacier theatre railway orchard satellite museum bridge library".split()

SHOP_FIELDS = ("name", "price", "sku", "brand", "stock")
ARTICLE_FIELDS = ("headline", "author", "date", "section")
E = html.escape


def money(v, style="pl"):
    whole, cents = f"{v:.2f}".split(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return f"{' '.join(groups)},{cents} zł" if style == "pl" else f"PLN {','.join(groups)}.{cents}"


def shop_record(rng):
    price = round(rng.uniform(15, 4800), 2)
    return {"name": f"{rng.choice(ADJ)} {rng.choice(NOUN)} {rng.randint(100, 999)}", "price": price,
            "old": round(price * rng.uniform(1.1, 1.6), 2), "sku": f"{rng.choice('ABCDEF')}{rng.randint(10000, 99999)}",
            "brand": rng.choice(BRANDS), "stock": str(rng.randint(1, 400)),
            "promo": rng.random() < 0.3,
            "related": [{"name": f"{rng.choice(ADJ)} {rng.choice(NOUN)} {rng.randint(100, 999)}",
                         "price": round(rng.uniform(15, 4800), 2)} for _ in range(3)]}


def article_record(rng):
    d = f"{rng.randint(2024, 2026)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
    people = rng.sample([f"{a} {b}" for a in FIRST for b in LAST], 5)
    title = f"The {rng.choice(TOPICS)} and the {rng.choice(TOPICS)} of {rng.randint(1900, 2026)}"
    return {"headline": title, "author": people[0], "date": d, "section": rng.choice(SECTIONS),
            "commenters": people[1:4], "more": [f"A {rng.choice(TOPICS)} report {rng.randint(10, 99)}" for _ in range(3)],
            "updated": f"{rng.randint(2024, 2026)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
            "body": [" ".join(rng.choice(TOPICS) for _ in range(30)) for _ in range(4)]}


def _cls(change):
    """class name -> the name the page uses"""
    if change in ("renamed_classes", "renamed_and_no_jsonld"):
        return lambda c: "x" + format(sum(ord(ch) * 31 ** i for i, ch in enumerate(c)) % 16 ** 6, "06x")
    if change == "swapped_classes":
        swap = {"price": "old-price", "old-price": "price", "sku": "brand", "brand": "sku",
                "byline": "updated", "updated": "byline"}
        return lambda c: swap.get(c, c)
    return lambda c: c


def _shell(title, head, body, k):
    return (f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>{E(title)}</title>{head}</head><body>"
            f"<header class=\"{k('top')}\"><a href=\"/\">Home</a><span class=\"{k('phone')}\">Call 555 0100</span></header>"
            f"{body}<footer class=\"{k('bottom')}\"><p>Free delivery over 200,00 zł</p></footer></body></html>")


def shop_page(r, change, rng):
    if change == "wrong_page_type":
        items = "".join(f"<li><a href=\"/p/{i}\">{E(x['name'])}</a> <span class=\"price\">{money(x['price'])}</span></li>"
                        for i, x in enumerate(r["related"]))
        return _shell("All products", "", f"<main><h1>Category</h1><ul class=\"grid\">{items}</ul></main>", lambda c: c)
    if change == "ab_variant":
        change = "redesign" if rng.random() < 0.5 else "same"
    k = _cls(change)
    style = "us" if change == "other_number_format" else "pl"
    price, old = money(r["price"], style), money(r["old"], style)
    ld = "" if change in ("no_jsonld", "redesign_no_jsonld", "renamed_and_no_jsonld") else (
        '<script type="application/ld+json">' + json.dumps({
            "@context": "https://schema.org", "@type": "Product", "name": r["name"], "sku": r["sku"],
            "brand": {"@type": "Brand", "name": r["brand"]},
            "offers": {"@type": "Offer", "priceCurrency": "PLN",
                       "price": r["old"] if change == "stale_jsonld" else r["price"]}}) + "</script>")
    gone = {"sku", "brand"} if change == "missing_fields" else set()
    if gone and ld:
        ld = ld.replace(f'"sku": "{r["sku"]}", ', "").replace(
            f'"brand": {{"@type": "Brand", "name": "{r["brand"]}"}}, ', "")
    related = "".join(f"<li class=\"{k('card')}\"><span class=\"{k('name')}\">{E(x['name'])}</span>"
                      f"<span class=\"{k('price')}\">{money(x['price'], style)}</span></li>" for x in r["related"])
    if change.startswith("redesign"):
        promo = f"<del>{old}</del> " if r["promo"] else ""
        rows = [("Brand", r["brand"]), ("SKU", r["sku"]), ("In stock", r["stock"])]
        rng.shuffle(rows)
        table = "".join(f"<tr><th>{a}</th><td>{E(b)}</td></tr>" for a, b in rows)
        body = (f"<main><section class=\"pdp-hero\"><div class=\"pdp-title\"><h1>{E(r['name'])}</h1></div>"
                f"<table class=\"specs\">{table}<tr><th>Price</th><td>{promo}<b>{price}</b></td></tr></table></section>"
                f"<aside><h2>You may also like</h2><ul>{related}</ul></aside></main>")
        return _shell(r["name"] + " | Shop", ld, body, k)
    label = {"label_reworded": {"Price": "Our price", "SKU": "Item no.", "Brand": "Made by", "In stock": "Pieces left"}}.get(change, {})
    lab = lambda t: label.get(t, t)  # noqa: E731
    price_html = f"<span class=\"{k('price')}\">{price}</span>"
    if change == "split_price":
        whole, cents = price.split(",")
        price_html = f"<span class=\"{k('price')}\">{whole}<sup>{cents[:2]}</sup><small>zł</small></span>"
    promo = ""
    if r["promo"] or change == "promo_same_class":
        cls = "price" if change == "promo_same_class" else "old-price"
        promo = f"<span class=\"{k(cls)}\">{old}</span> "
    title = f"<h1 class=\"{k('title')}\">{E(r['name'])}</h1>"
    pricing = f"<p class=\"{k('pricing')}\"><strong>{lab('Price')}:</strong> {promo}{price_html}</p>"
    decoy = ""
    if change == "decoy_label":
        decoy = (f"<p class=\"note\"><strong>Price:</strong> <span>{money(r['related'][0]['price'])}</span> with a subscription</p>"
                 f"<dl><dt>SKU</dt><dd>{r['sku'][::-1]}</dd></dl>")
    dl = "".join(f"<dt>{lab(a)}</dt><dd class=\"{k(c)}\">{E(b)}</dd>" for a, c, b in (
        ("SKU", "sku", r["sku"]), ("Brand", "brand", r["brand"]), ("In stock", "stock", r["stock"])) if c not in gone)
    info = f"<dl class=\"{k('info')}\">{dl}</dl>"
    order = [title, pricing, info]
    if change == "reordered":
        order = [info, pricing, title]
    main = "".join(order)
    if change == "extra_wrappers":
        main = f"<div class=\"grid\"><div class=\"col\"><div>{main}</div></div></div>"
    rel = f"<section class=\"{k('related')}\"><h2>Related</h2><ul>{related}</ul></section>"
    body = (rel + decoy + main) if change == "related_first" else decoy + main + rel
    return _shell(r["name"] + " | Shop", ld, f"<main>{body}</main>", k)


def article_page(r, change, rng):
    if change == "wrong_page_type":
        items = "".join(f"<article><h2>{E(t)}</h2><span class=\"byline\">{E(p)}</span></article>"
                        for t, p in zip(r["more"], r["commenters"]))
        return _shell("Latest", "", f"<main><h1>Latest news</h1>{items}</main>", lambda c: c)
    if change == "ab_variant":
        change = "redesign" if rng.random() < 0.5 else "same"
    k = _cls(change)
    ld = "" if change in ("no_jsonld", "redesign_no_jsonld", "renamed_and_no_jsonld") else (
        '<script type="application/ld+json">' + json.dumps({
            "@context": "https://schema.org", "@type": "NewsArticle", "headline": r["headline"],
            "datePublished": r["updated"] if change == "stale_jsonld" else r["date"],
            "dateModified": r["updated"], "articleSection": r["section"],
            "author": {"@type": "Person", "name": r["author"]}}) + "</script>")
    gone = {"author", "section"} if change == "missing_fields" else set()
    if gone and ld:
        ld = ld.replace(f', "author": {{"@type": "Person", "name": "{r["author"]}"}}', "").replace(
            f'"articleSection": "{r["section"]}", ', "")
    text = "".join(f"<p>{E(p)}</p>" for p in r["body"])
    comments = "".join(f"<li class=\"{k('comment')}\"><span class=\"{k('byline')}\">{E(p)}</span> <p>I liked it.</p></li>"
                       for p in r["commenters"])
    comments = f"<section class=\"{k('comments')}\"><h2>Comments</h2><ul>{comments}</ul></section>"
    if change.startswith("redesign"):
        body = (f"<main><nav class=\"crumbs\"><a href=\"/\">Home</a> / <a href=\"/s\">{E(r['section'])}</a></nav>"
                f"<article><header><h1>{E(r['headline'])}</h1><div class=\"meta\">By <a href=\"/a\" rel=\"author\">{E(r['author'])}</a>"
                f" on <time datetime=\"{r['date']}\">{r['date']}</time></div></header>{text}</article>{comments}</main>")
        return _shell(r["headline"], ld, body, k)
    word = (lambda t: {"Published": "First posted", "By": "Words"}.get(t, t)) if change == "label_reworded" else (lambda t: t)
    sec = "" if "section" in gone else f"<a class=\"{k('section')}\" href=\"/s\">{E(r['section'])}</a>"
    by = "" if "author" in gone else f"<span>{word('By')}</span> <span class=\"{k('byline')}\">{E(r['author'])}</span>"
    head = f"<h1 class=\"{k('headline')}\">{E(r['headline'])}</h1>"
    meta = (f"<div class=\"{k('meta')}\">{by} <span>{word('Published')}</span> <time class=\"{k('date')}\">{r['date']}</time> "
            f"<span>Updated</span> <time class=\"{k('updated')}\">{r['updated']}</time></div>")
    if change == "decoy_label":
        meta = f"<div class=\"note\"><span>By</span> <span>{E(r['commenters'][0])}</span> (photo)</div>" + meta
    top = [sec, head, meta]
    if change == "reordered":
        top = [meta, head, sec]
    inner = "".join(top) + text
    if change == "extra_wrappers":
        inner = f"<div class=\"grid\"><div>{inner}</div></div>"
    body = f"<article>{inner}</article>"
    body = comments + body if change == "related_first" else body + comments
    return _shell(r["headline"], ld, f"<main>{body}</main>", k)


def truth(kind, r, change):
    """The values a reader sees on the page; None when the page does not have the field."""
    if change == "wrong_page_type":
        return dict.fromkeys(SHOP_FIELDS if kind == "shop" else ARTICLE_FIELDS)
    out = {f: r[f] for f in (SHOP_FIELDS if kind == "shop" else ARTICLE_FIELDS)}
    if change == "missing_fields":
        out.update({"sku": None, "brand": None} if kind == "shop" else {"author": None, "section": None})
    return out


def dataset(kind, change, n, seed):
    """n (url, html, truth) of one layout change."""
    rng = random.Random(f"{kind}:{change}:{seed}")
    rec, page = (shop_record, shop_page) if kind == "shop" else (article_record, article_page)
    out = []
    for i in range(n):
        r = rec(rng)
        out.append((f"https://{kind}.test/{change}/{i}", page(r, change, rng), truth(kind, r, change)))
    return out
