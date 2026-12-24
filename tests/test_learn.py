"""Learning a recipe from example values and reading other pages with it."""
import json
import pathlib
import random
import sys
import time
import tracemalloc

import pytest

from ww_scraper.actor import _add_up, run_actor
from ww_scraper.learn import (_SUP, LearnError, Shape, View, _exact, _raw_text, check_recipe, drift, extract, holds, learn,
                              names_of, parse_number, repair, values_at)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "bench" / "learn"))
from pages import DEV, HELD_OUT, dataset  # noqa: E402


def page(name="Oak Lamp", price="49,99 zł", brand="Nordhem", cls="price", ld=None, extra="", title=None):
    data = f'<script type="application/ld+json">{json.dumps(ld)}</script>' if ld else ""
    return (f"<html><head><title>{title or name} | Shop</title>{data}</head><body><main><h1>{name}</h1>"
            f"<p><b>Price:</b> <span class='{cls}'>{price}</span></p>"
            f"<dl><dt>Brand</dt><dd class='brand'>{brand}</dd></dl>{extra}</main></body></html>")


def two(**kw):
    return [("https://a.test/1", page(**kw), {"name": "Oak Lamp", "price": 49.99, "brand": "Nordhem"}),
            ("https://a.test/2", page("Steel Chair", "120,00 zł", "Falco", **kw),
             {"name": "Steel Chair", "price": 120, "brand": "Falco"})]


# --- numbers ---

@pytest.mark.parametrize("text,decimal,want", [
    ("49,99 zł", None, 49.99), ("$1,234.50", None, 1234.5), ("1.234,50 €", None, 1234.5), ("PLN1200", None, 1200),
    ("3 950,66 zł", None, 3950.66), ("3\u00a0950,66", None, 3950.66), ("12'345.60 CHF", None, 12345.6), ("1,234,567", None, 1234567),
    ("1.234", None, None), ("1.234", ",", 1234), ("1,234", ",", None), ("0.125", None, 0.125),
    ("49 99", None, None), ("12 05 2026", None, None), ("10 - 20 zł", None, None), ("2 for 30", None, None),
    ("-5,50", None, -5.5), ("no digits", None, None), ("", None, None), ("9" * 30, None, None),
    (f"49{_SUP}99zł", None, 49.99), (f"1 049{_SUP} 99 zł", None, 1049.99), ("v1.2.3", None, None),
    ("3.129", ",", 3129), (_exact("3.129"), ",", 3.129), (_exact("1299.00"), None, 1299), (_exact("1.2.3"), None, None),
])
def test_parse_number(text, decimal, want):
    assert parse_number(text, decimal) == want


def test_shapes():
    assert Shape.of([1, 2.5]).kind == "number" and Shape.of(["$5", "$7.50"]).kind == "money"
    code = Shape.of(["C48932", "D10000"])
    assert code.kind == "code" and code.fits("A1") and not code.fits("Nordhem") and not code.fits("12345")
    assert Shape.of(["0012", "0400"]).key("0012") != Shape.of(["0012", "0400"]).key("12")
    assert Shape.of(["Oak Lamp 100", "Tray 7"]).kind == "text"


# --- learning ---

def test_learned_recipe_reads_another_page_and_says_how():
    recipe = learn(two())
    assert check_recipe(json.loads(json.dumps(recipe))) == []
    got = extract(recipe, page("Birch Tray", "7,50 zł", "Orla"), "https://a.test/3")
    assert got["fields"] == {"name": "Birch Tray", "price": 7.5, "brand": "Orla"} and got["issues"] == {}
    assert set(got["evidence"]["price"]["signals"]) >= {"name", "label"}


def test_values_come_back_in_the_form_the_example_had():
    ex = [(u, h, {"price": t}) for (u, h, _), t in zip(two(), ("49,99 zł", "120,00 zł"))]
    assert extract(learn(ex), page(price="7,50 zł"))["fields"]["price"] == "7,50 zł"


def test_a_value_that_is_not_on_the_page_is_an_error_with_the_field_name():
    with pytest.raises(LearnError, match="colour: the value 'Blue' is not on https://a.test/1"):
        learn([("https://a.test/1", page(), {"colour": "Blue", "name": "Oak Lamp"})])
    with pytest.raises(LearnError, match="price: the value '41.4' is not on https://a.test/2; .*\"render\": true"):
        learn([(u, h, {"price": v}) for (u, h, _), v in zip(two(), (49.99, 41.4))])
    with pytest.raises(LearnError, match="some examples are numbers"):
        learn([(u, h, {"price": v}) for (u, h, _), v in zip(two(), (49.99, "120,00 zł"))])


def test_a_value_that_is_there_in_another_place_each_time_is_not_called_missing():
    pages = ["<p>1.299,00 zł 3 pcs</p>", "<p>Now 5</p><i>7.5</i>", '<meta property="product:price:amount" content="7.5">',
             '<script type="application/ld+json">{"@type":"Offer","price":"7.5"}</script>']
    for html, value in zip(pages, (1299, 7.5, 7.5, 7.5)):
        with pytest.raises(LearnError, match="no place gives|only its position"):
            learn([("https://a.test/1", page(), {"price": 49.99}), ("https://a.test/2", html, {"price": value})])


def test_two_equal_values_are_told_apart_by_the_second_example():
    def with_old(price, old):
        return page(price=price, extra=f"<p>Before: <i class='old'>{old}</i></p>")
    ex = [("https://a.test/1", with_old("50,00 zł", "50,00 zł"), {"price": 50}),
          ("https://a.test/2", with_old("40,00 zł", "60,00 zł"), {"price": 40})]
    assert extract(learn(ex), with_old("10,00 zł", "99,00 zł"))["fields"]["price"] == 10


def test_conflict_is_null_with_both_values_named():
    ld = lambda p: {"@type": "Product", "offers": {"price": p}}  # noqa: E731
    ex = [("https://a.test/1", f"<main><i class='p'>49.99</i></main><script type='application/ld+json'>{json.dumps(ld(49.99))}</script>", {"price": 49.99}),
          ("https://a.test/2", f"<main><i class='p'>12.50</i></main><script type='application/ld+json'>{json.dumps(ld(12.5))}</script>", {"price": 12.5})]
    got = extract(learn(ex), f"<main><i class='p'>30.00</i></main><script type='application/ld+json'>{json.dumps(ld(99))}</script>")
    assert got["fields"]["price"] is None
    assert "signals disagree" in got["issues"]["price"] and "30.00" in got["issues"]["price"] and "99" in got["issues"]["price"]


def test_a_reworded_page_title_is_not_a_conflict_but_another_name_is():
    recipe = learn([(u, h.replace("<h1>", "<div class='n'>").replace("</h1>", "</div>").replace(" | Shop", ""), {"name": f["name"]})
                    for u, h, f in two()])
    assert {x["kind"] for x in recipe["fields"]["name"]["locators"]} >= {"name", "title"}

    def read(name, title):
        html = page(name, title=title).replace("<h1>", "<div class='n'>").replace("</h1>", "</div>").replace(" | Shop", "")
        return extract(recipe, html)["fields"]["name"]
    assert read("Tree Runner - Black", "Tree Runner | Everyday Sneakers") == "Tree Runner - Black"
    assert read("Tree Runner NZ - Black (White Sole)", "Tree Runner NZ Shoes | Light, Breathable Everyday Sneakers") is not None
    assert read("Tree Runner - Black", "Canvas Tote Bag") is None


def test_struck_out_prices_are_not_read_and_two_in_a_row_are_undecided():
    recipe = learn(two())
    assert extract(recipe, page(price="<del>80,00 zł</del> 60,00 zł"))["fields"]["price"] == 60
    both = page().replace("<span class='price'>49,99 zł</span>", "<i>80,00 zł</i> <i>60,00 zł</i>")
    assert extract(recipe, both)["fields"]["price"] is None


def test_position_alone_never_gives_a_value():
    ex = [("https://a.test/1", "<main><p>Oak Lamp</p><p>x</p></main>", {"name": "Oak Lamp"}),
          ("https://a.test/2", "<main><p>Steel Chair</p><p>x</p></main>", {"name": "Steel Chair"})]
    with pytest.raises(LearnError, match="only its position"):
        learn(ex)


def test_another_kind_of_page_gives_nothing():
    got = extract(learn(two()), "<html><title>Contact</title><main><h1>Contact us</h1><p>Write.</p></main></html>")
    assert set(got["fields"].values()) == {None} and "does not look like the examples" in got["issues"]["name"]


@pytest.mark.parametrize("data", ["ld", "microdata", "meta", "content", "data element"])
def test_a_price_with_three_decimals_is_not_a_thousand(data):
    """Diesel at 6,459 zl: in JSON and in attributes a dot is the decimal mark, whatever the page shows."""
    def station(name, shown, price):
        ld = {"@type": "Product", "name": name, "offers": {"@type": "Offer", "price": price}} if data == "ld" else None
        attr = {"microdata": f"<meta itemprop='price' content='{price}'>", "content": f"<b class='exact' content='{price}'></b>",
                "data element": f"<data itemprop='price' value='{price}'></data>"}.get(data, "")
        if data in ("microdata", "data element"):
            attr = f"<div itemscope itemtype='https://schema.org/Offer'>{attr}</div>"
        made = page(name, shown + " zł", ld=ld, extra=attr)
        return made.replace("<head>", f"<head><meta property='product:price:amount' content='{price}'>") if data == "meta" else made
    recipe = learn([("https://a.test/1", station("Diesel", "6,45", "6.45"), {"name": "Diesel", "price": 6.45}),
                    ("https://a.test/2", station("Petrol", "6,59", "6.59"), {"name": "Petrol", "price": 6.59})])
    got = extract(recipe, station("Gas", "3,129", "3.129"), "https://a.test/3")
    assert got["fields"] == {"name": "Gas", "price": 3.129}, got["issues"]


@pytest.mark.parametrize("ld", [True, False])
def test_a_product_without_a_price_does_not_get_that_of_the_one_beside_it(ld):
    def item(name, price, extra=""):
        data = {"@type": "Product", "name": name, **({"offers": {"@type": "Offer", "price": price}} if price else {})}
        text = page(name, f"{price} zł" if price else "", ld=data if ld else None, extra=extra)
        return text if price else text.replace("<p><b>Price:</b> <span class='price'></span></p>", "<p>Ask for it</p>")
    recipe = learn([("https://a.test/1", item("Oak Lamp", "49.99"), {"name": "Oak Lamp", "price": 49.99}),
                    ("https://a.test/2", item("Ash Lamp", "59.99"), {"name": "Ash Lamp", "price": 59.99})])
    beside = "<div><h2>See also</h2><p>Table <span class='price'>999.00 zł</span></p></div>"
    got = extract(recipe, item("Elm Lamp", None, beside), "https://a.test/3")
    assert got["fields"] == {"name": "Elm Lamp", "price": None}
    assert "at another place than in the examples" in got["issues"]["price"]
    assert extract(recipe, item("Elm Lamp", "79.99", beside), "https://a.test/3")["fields"]["price"] == 79.99


def test_min_signals():
    recipe = learn(two())
    lone = page(price="5,00 zł").replace("<b>Price:</b>", "")
    assert extract(recipe, lone)["fields"]["price"] == 5
    assert "2 signals asked for" in extract(recipe, lone, min_signals=2)["issues"]["price"]


def test_attributes_dates_and_links_can_be_examples():
    def html(day, n):
        return (f"<main><h1>T{n}</h1><time class='d' datetime='{day}'>long ago</time><a class='pdf' href='/f/{n}.pdf'>PDF</a></main>"
                f"<script type='application/ld+json'>{{\"@type\":\"Article\",\"datePublished\":\"{day}T10:00:00Z\"}}</script>")
    ex = [(f"https://a.test/{n}", html(d, n), {"date": d, "file": f"https://a.test/f/{n}.pdf"})
          for n, d in ((1, "2026-01-02"), (2, "2026-03-04"))]
    got = extract(learn(ex), html("2026-05-06", 3), "https://a.test/3")["fields"]
    assert got == {"date": "2026-05-06", "file": "https://a.test/f/3.pdf"}


def test_benchmark_threshold_holds():
    """The release threshold of bench/learn/README.md, on fewer pages."""
    wrong = values = 0
    for kind in ("shop", "article"):
        recipe = learn(dataset(kind, "same", 2, 7))
        for change in DEV + HELD_OUT:
            for url, html, truth in dataset(kind, change, 8, 23):
                got = extract(recipe, html, url)["fields"]
                values += len(truth)
                wrong += sum(got[f] is not None and got[f] != truth[f] for f in truth)
    assert values > 1000 and wrong * 1000 <= 5 * values


# --- drift and repair ---

def test_drift_names_the_lost_signal_and_repair_learns_the_new_one():
    recipe = learn(two())
    pages = []
    for i, (n, p, b) in enumerate([("Birch Tray", "7,50 zł", "Orla"), ("Slate Bench", "310,00 zł", "Vento"), ("Ivory Rug", "95,20 zł", "Karst")]):
        ld = {"@type": "Product", "name": n}
        html = page(n, p, b, cls="amount", ld=ld)
        pages.append((f"https://a.test/n{i}", html, extract(recipe, html)))
    held = {}
    for one in pages:
        _add_up(held, holds(recipe, *one))
    d = drift(recipe, len(pages), held)
    assert d["price"]["signals"]["name"] == 0 and d["price"]["signals"]["label"] == 1
    fresh = repair(recipe, pages)
    kinds = {loc["kind"] for loc in fresh["fields"]["name"]["locators"]}
    assert "jsonld" in kinds                                    # a signal the old recipe did not have
    assert extract(fresh, pages[0][1])["fields"]["name"] == "Birch Tray"


# --- hostile input ---

@pytest.mark.parametrize("bad", [
    None, [], {}, {"recipe": 2, "fields": {}}, {"recipe": 1, "fields": {"a": {"locators": []}}},
    {"recipe": 1, "fields": {"a": {"shape": {"kind": "text"}, "locators": [{"kind": "exec", "x": "1"}]}}},
    {"recipe": 1, "fields": {"a": {"shape": {"kind": "text"}, "locators": [{"kind": "name"}]}}},
    {"recipe": 1, "fields": {"a": {"shape": {"kind": "text"}, "locators": [{"kind": "name", "name": 5}]}}},
    {"recipe": 1, "fields": {"a": {"shape": {"kind": "code", "patterns": "x"}, "locators": [{"kind": "heading"}]}}},
])
def test_bad_recipes_are_refused(bad):
    assert check_recipe(bad)


def test_hostile_pages_stay_fast():
    recipe = learn(two())
    n = 20_000
    for html in ("<div class='price'>" * n, "<main>" + "<p class='price'>1,00 zł</p>" * n, "<b>Price:</b><i>" * n,
                 "<main><p>" + "<span class='brand'>" * 150 + "x" * 100_000, "<p>" + "1 " * n * 5,
                 "<dl>" + "<dt>Price</dt><dd>1</dd>" * n, "<main>" + "<div class='a1x b2x c3x price'>" * 150 + "<i>v</i>" * 50_000,
                 "<title>" + "Lamp | " * 500_000):
        t0 = time.process_time()
        extract(recipe, html)
        assert time.process_time() - t0 < 5, html[:40]


def test_nested_text_is_not_kept_once_per_level():
    tracemalloc.start()
    try:
        extract(learn(two()), "<main>" + "<div class='price'>" * 150 + "x" * 1_000_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 20_000_000                # it was one copy per level: 160 MB


def test_a_page_too_large_to_read_as_a_whole_gives_nulls(monkeypatch):
    recipe = learn(two())
    monkeypatch.setattr("ww_scraper.learn.MAX_NODES", 20)
    got = extract(recipe, page(extra="<p>more</p>" * 30))
    assert set(got["fields"].values()) == {None} and "too large" in got["issues"]["price"]
    with pytest.raises(LearnError, match="too large"):
        learn([(u, h + "<p>x</p>" * 30, f) for u, h, f in two()])


def test_the_index_of_a_page_says_what_a_walk_over_it_says():
    """raw(), found() and struck against their plain definitions, on generated markup."""
    rng = random.Random(5)
    tags = ("div", "p", "span", "b", "ul", "li", "del", "sup", "section", "table", "tr", "td", "script")
    for _ in range(40):
        html = "<html class='js'><body>"
        for _ in range(150):
            r = rng.random()
            html += (f"<{rng.choice(tags)} class='c{rng.choice('abcd')}x'>" if r < .45 else
                     f"</{rng.choice(tags)}>" if r < .75 else rng.choice(("word ", " 12,50", "\n  ", "x")))
        v = View(html)

        def up(n):
            while n.parent is not None:
                n = n.parent
                yield n
        for n in v.nodes:
            assert v.raw(n).split() == _raw_text(n).split()
            assert (id(n) in v.struck) == any(x.tag in ("del", "s", "strike") for x in (n, *up(n)))
        free = [n for n in v.nodes if id(n) not in v.struck]
        for name in ("class=cax", "class=cbx", "class=js", "class=none"):
            assert v.found({"name": name}) == [n for n in free if name in names_of(n)]
            for tag in ("div", "b", "td"):
                assert v.found({"tag": tag, "within": name}) == [
                    n for n in free if n.tag == tag and any(name in names_of(x) for x in up(n))]


def test_place_locator_matches_its_own_path():
    v = View(page())
    loc = next(x for x in learn(two())["fields"]["brand"]["locators"] if x["kind"] == "place")
    assert list(values_at(loc, v, Shape("text", longest=10)).values()) == ["Nordhem"]


def test_a_link_that_is_no_url_is_not_a_value_and_not_an_error():
    doc = '<main><h1>{0}</h1><a class="doc" href="{1}">Get</a></main>'
    recipe = learn([(f"https://a.test/{i}", doc.format(t, f"/{i}.pdf"), {"t": t, "doc": f"https://a.test/{i}.pdf"})
                    for i, t in enumerate(("A one", "B two"))])
    for href in ("http://[bad", "javascript:alert(1)", "data:text/html,x", "/" + "x" * 50_000):
        got = extract(recipe, doc.format("C three", href), "https://a.test/3")
        assert got["fields"] == {"t": "C three", "doc": None} and "doc" in got["issues"]


# --- the actor ---

def put(site, i, **kw):
    site.signals[f"/signals/p{i}"] = (page(**kw), None, None)
    return f"{site.base}/signals/p{i}"


def test_extract_actor_learns_saves_and_reuses(site, storage):
    a, b = put(site, 1), put(site, 2, name="Steel Chair", price="120,00 zł", brand="Falco")
    c = put(site, 3, name="Birch Tray", price="7,50 zł", brand="anna@example.com")
    ex = [{"url": u, "fields": f} for u, (_, _, f) in zip((a, b), two())]
    rec = run_actor("extract", {"startUrls": [a, b, c], "examples": ex, "recipeName": "shop", "minIntervalSecs": 0},
                    storage, allow_loopback=True)
    assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
    items = list(storage.dataset(rec["id"]).iter_items())
    assert [i["fields"]["price"] for i in items] == [49.99, 120, 7.5]
    assert items[2]["fields"]["brand"] == "[email]" and "masked" in items[2]["issues"]["brand"]
    assert "anna@" not in json.dumps(items)
    out = storage.kv(rec["id"]).get("OUTPUT")
    assert out["recipe"] == "learned" and out["filled"] == {"name": 3, "price": 3, "brand": 3}
    table = storage.dataset(rec["id"]).export("csv", view="overview")[0].decode("utf-8").splitlines()
    assert table[0] == "url,fields.name,fields.price,fields.brand" and table[1].endswith("Oak Lamp,49.99,Nordhem")
    rec = run_actor("extract", {"startUrls": [c], "recipeName": "shop", "minIntervalSecs": 0}, storage, allow_loopback=True)
    assert storage.kv(rec["id"]).get("OUTPUT")["recipe"] == "saved" and rec["itemCount"] == 1


def test_extract_actor_explains_what_it_cannot_do(site, storage):
    a = put(site, 1)
    for inp, why in (({"startUrls": [a]}, "give examples"), ({"startUrls": [a], "recipeName": "nope"}, "no recipe named"),
                     ({"startUrls": [a], "recipe": {"recipe": 9}}, "not a recipe"),
                     ({"startUrls": [a], "examples": [{"url": a, "fields": {"x": "Zebra"}}]}, "'Zebra' is not on"),
                     ({"startUrls": [a], "examples": [{"url": a, "fields": {"x": True}}]}, "expected text")):
        rec = run_actor("extract", dict(inp, minIntervalSecs=0), storage, allow_loopback=True)
        assert rec["status"] == "FAILED" and why in rec["statusMessage"], rec["statusMessage"]


def test_extract_actor_proposes_a_recipe_when_the_site_changed(site, storage):
    ex = [{"url": put(site, i), "fields": f} for i, (_, _, f) in enumerate(two())]
    site.signals["/signals/p1"] = (two()[1][1], None, None)
    run_actor("extract", {"startUrls": [ex[0]["url"]], "examples": ex, "recipeName": "s", "minIntervalSecs": 0}, storage, allow_loopback=True)
    urls = [put(site, 10 + i, name=f"Vase {w}", price=f"{i}5,00 zł", brand=w, cls="amount", ld={"@type": "Product", "name": f"Vase {w}"})
            for i, w in enumerate(("Orla", "Karst", "Lumen"), 1)]
    rec = run_actor("extract", {"startUrls": urls, "recipeName": "s", "minIntervalSecs": 0}, storage, allow_loopback=True)
    kv = storage.kv(rec["id"])
    assert kv.get("OUTPUT")["weakSignals"] == {"price": ["name"]}
    assert "RECIPE_PROPOSED" in kv.keys() and storage.kv("recipes").get("s") == kv.get("RECIPE")
