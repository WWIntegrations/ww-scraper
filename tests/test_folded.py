"""Text that is hidden now and part of the page all the same: what a visitor can open, and a page that a script shows as a
whole. The first is counted, the second marked. Offline."""
import json
import time

import pytest

from raw_site import RawSite, answer
from ww_scraper import run_actor
from ww_scraper.extract import parse_html
from ww_scraper.reading import open_page

URL = "https://e.org/a"
PAGE = "<html><body><main><h1>Lamp</h1><p>" + "A lamp for the desk. " * 20 + "</p>{}</main></body></html>"
OFF = 'style="display:none"'
LONG = "The owl went past the harbour at night. " * 30


def read(body, **kw):
    return parse_html(body, URL, hidden=True, **kw)


@pytest.mark.parametrize("html", [
    "<details><summary>More</summary>SHOWN</details>",
    f"<div role=tablist><button aria-controls=t2>Size</button></div><div id=t2 {OFF}>SHOWN</div>",
    "<div role=tabpanel hidden>SHOWN</div>", f'<a data-bs-target="#c1">More</a><div id=c1 {OFF}>SHOWN</div>',
    f'<div class="product-accordion"><h3>Size</h3><div {OFF}>SHOWN</div></div>', f'<div class="tab-pane fade" {OFF}>SHOWN</div>',
    f'<div class="ProductTabs_panel"><div><div {OFF}>SHOWN</div></div></div>', "<div class=faqAnswer hidden>SHOWN</div>",
    f"<h3>Do you ship abroad?</h3><div {OFF}>SHOWN</div>",
    f"<div><span>Wysyłacie za granicę ?</span></div><div {OFF}>SHOWN</div>",
    f"<p>配送できますか？</p><div {OFF}>SHOWN</div>", "<dl><dt>Is it <b>loud</b>?</dt><dd hidden>SHOWN</dd></dl>",
    "<h3><button>Shipping</button></h3><div hidden>SHOWN</div>", "<h3 aria-expanded=false>Shipping</h3><div>a</div>"
    "<h3><span aria-expanded=false>Costs</span></h3><div style='visibility:hidden'>SHOWN</div>",
    "<p hidden=until-found>SHOWN</p>"])
def test_what_a_visitor_can_open_stays_and_is_counted(html):
    page = read(PAGE.format(html))
    assert "SHOWN" in page.markdown and page.hidden_text == "" and page.hidden_by == [] and not page.shown_by_script
    assert page.folded == 5


@pytest.mark.parametrize("html", [
    f"<div {OFF}>SECRET</div>", f'<div class="modal tab-pane" {OFF}>SECRET</div>',
    f'<div role=dialog class=tabs {OFF}>SECRET</div>',
    f'<button aria-controls=m>Menu</button><ul id=m class="dropdown-menu" {OFF}><li>SECRET</ul>',
    f"<h3>Shipping</h3><div {OFF}>SECRET</div>",
    f"<p>{'Long sentences. ' * 20}Is it so?</p><div {OFF}>SECRET</div>",
    "<div class=tabs><p style='font-size:0'>SECRET</p></div>",
    "<div class=tabs><p style='position:absolute;left:-9999px'>SECRET</p></div>", "<h3>Why?</h3><dialog>SECRET</dialog>",
    "<h3>Why?</h3><div popover>SECRET</div>", f'<div class="tabs"><div><div><div {OFF}>SECRET</div></div></div></div>',
    f"<div class=table {OFF}>SECRET</div>"])
def test_the_rest_stays_hidden(html):
    page = read(PAGE.format(html))
    assert "SECRET" not in page.markdown and page.hidden_text.strip("- ") == "SECRET" and page.folded == 0


def test_what_is_hidden_inside_of_it_stays_hidden():
    page = read(PAGE.format(f"<h3>Why?</h3><div {OFF}>SHOWN<p hidden>SECRET</p><details><summary>a</summary>b</details></div>"))
    assert "SHOWN" in page.markdown and page.hidden_text == "SECRET" and page.folded == len("SHOWN" + "a" + "b")   # once


@pytest.mark.parametrize("html", [
    f"<div id=app {OFF}>{{}}</div>", "<div style='visibility:hidden'><main>{}</main></div>",
    "<div hidden>{}</div>", "<main hidden>{}</main>",
    f"<body {OFF}>{{}}</body>", "<html style='visibility:hidden'><body>{}",
    f"<header>Owls</header><div {OFF}>{{}}</div><footer>Imprint</footer>"])
def test_a_page_that_a_script_shows_is_read(html):
    for kw in ({}, {"whole": True}, {"article": True}):
        page = read(html.format(f"<h1>Owls</h1><p>{LONG}</p><p hidden>SECRET</p>"), **kw)
        assert page.markdown.count("The owl went") == 30 and page.shown_by_script and page.hidden_text == "SECRET"
    assert page.article.startswith("The owl went")
    assert not parse_html(html.format(LONG), URL).shown_by_script       # nobody asked


@pytest.mark.parametrize("html", [
    f"<main><p>Owls.</p></main><div class=cookie-consent {OFF}><p>{LONG}</p></div>",
    f"<main><p>Owls.</p></main><dialog><p>{LONG}</p></dialog>",
    f"<main><p>Owls.</p></main><div role=dialog {OFF}><p>{LONG}</p></div>",
    f"<main><p>Owls.</p></main><div {OFF}><p>Later, later.</p></div>",
    f"<main><p>Owls.</p></main><p style='font-size:0'>{LONG}</p>",
    f"<main><p>{'Falcons fly by day. ' * 50}</p></main><div {OFF}><p>{LONG * 9}</p></div>",
    f"<main><p>{'鳥は夜に飛びます。' * 25}</p></main><div {OFF}><p>{LONG * 9}</p></div>"])
def test_beside_a_page_that_shows_something_the_rest_is_no_page(html):
    page = read(f"<body>{html}</body>")
    assert "The owl went" not in page.markdown and "Later" not in page.markdown and not page.shown_by_script


def test_items_and_answers_say_so(storage):
    pages = {"/robots.txt": answer(404, b""),
             "/late": answer(200, f"<title>Owls</title><div id=app {OFF}><h1>Owls</h1><p>{LONG}</p></div>".encode(), "text/html"),
             "/faq": answer(200, PAGE.format(f"<h3>Do you ship?</h3><div {OFF}>To Malta.</div>").encode(), "text/html")}
    with RawSite(pages) as site:
        late = open_page(storage, site.base + "/late", allow_loopback=True).read()
        faq = open_page(storage, site.base + "/faq", allow_loopback=True).read()
        rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/late", site.base + "/faq"], "maxDepth": 0},
                        storage, allow_loopback=True)
    assert late["shownByScript"] is True and "The owl went" in late["text"] and "hiddenChars" not in late and "hint" not in late
    assert faq["foldedChars"] == len("To Malta.") and "To Malta." in faq["text"] and "shownByScript" not in faq
    items = {i["title"]: i for i in storage.dataset(rec["defaultDatasetId"]).items()}
    assert items["Owls"]["shownByScript"] is True and "hiddenText" not in json.dumps(list(items.values()))
    assert "To Malta." in next(i for t, i in items.items() if t != "Owls")["markdown"]


@pytest.mark.parametrize("many", [
    lambda n: "<h3>Why?</h3><div hidden>x</div>" * n, lambda n: "<div class=tabs>" + "<div hidden>x</div>" * n,
    lambda n: "<div><p>Why " * n + "?</p><div hidden>x</div></div>" * n,
    lambda n: "<h3><b>" + "<i>" * n + "Why?</h3><div hidden>x</div>" * n,
    lambda n: "<div hidden class=tabs>" * n + "x", lambda n: '<a aria-controls="a b c d">' * n + "<p id=a hidden>x</p>" * n,
    lambda n: "<details>" * n + "x"])
def test_many_of_them_take_time_in_proportion(many):
    times = []
    for n in (700, 2800):
        source = many(n)
        t0 = time.process_time()
        read(source)
        times.append(time.process_time() - t0)
    assert times[1] < 9 * times[0] + 0.3
