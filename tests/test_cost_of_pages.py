"""A page decides what stands in it, not how much work it makes: what a page costs, in time, in memory and in
characters written, stays in proportion to its length, and a run that is to stop stops in the middle of a page."""
import random
import threading
import time

import pytest

from ww_scraper import run_actor, tree
from ww_scraper.extract import MAX_LENGTHENED, parse_html, read_jsonld
from ww_scraper.stopping import pause, stoppable
from ww_scraper.tree import build_tree

URL = "https://a.test/x/"
LONG = "https://a.test/" + "a" * 7900 + "/"
TEXT = "Some words that make a sentence for the reader of this page, long enough to be its content. " * 3

# (a page of about 100 KB, seconds): each of them cost 5 seconds to several minutes, or a gigabyte
DEAR = {
    "one wide row": "<table><tr>" + "<td>a" * 9_000 + "</tr>" + "<tr><td>a" * 6_000 + "</table>",
    "lists in lists": "<hr><ul>" * 12_000,
    "quotes in quotes": "<blockquote>a\nb" * 7_000 + "x\n" * 5_000,
    "a void element of mathml": "<math><col>" * 9_000,
    "doctypes": " <!doctype>" * 9_000,
    "columns in columns": "<div>" * 150 + "<col>" * 18_000,
    "footers in footers": "<footer>" * 12_000,
    "headings in headings": "<h1><div>" * 11_000,
    "one long link": f'<p><a href="/{"a" * 50_000}">' + "<p>x" * 12_000,
    "one long class": f'<p><b class="{"a b c " * 8_000}">' + "<p>x" * 12_000,
    "many formats": "<b><i><u><s><tt><em>" * 10 + "<p>x" * 24_000,
    "hidden text in menus": '<nav>a <span hidden>b</span>' * 3_600,
    "contents": "".join(f"<h2>Title {i}</h2>" for i in range(2_000)) + "".join(
        "<ul>" + "".join(f'<li><a href="#a">Title {i}{j}</a></li>' for j in range(4)) + "</ul>" for i in range(700)),
    "types": "".join(f'<script type="application/ld+json">{{"@type":"T{i}"}}</script>' for i in range(1_900)),
    "lines about an article": f"<p>{TEXT}</p>" + "<div class=byline>By <a href=/a>A</a></div><h1>T</h1>" * 2_200
                              + f"<p>{TEXT}</p>",
    "captions in captions": f"<p>{TEXT}</p>" + "<div class=caption><figure><img src=a.png>x" * 2_600,
    "late parts": "".join(f'<!--$?--><template id="B:{i}"></template><!--/$--><div hidden id="S:{i}">x</div>'
                          f'<script>$RC("B:{i}","S:{i}")</script>' for i in range(900)),
    "late parts in late parts": '<template id="B:0"></template>' + "".join(
        f'<div hidden id="S:{i}">x<template id="B:{i + 1}"></template></div><script>$RC("B:{i}","S:{i}")</script>'
        for i in range(1_000)),
    "signs of late parts": '<script>$RC("B:0","S:0")</script>' + "<!--$?-->" * 11_000,
    "text between blocks": f"<p>{TEXT}</p>" + "a<summary>s</summary>" * 5_000,
    "quotations": f"<p>{TEXT}</p>" + "<blockquote>Q</blockquote>" * 4_000,
    "scripts before quotations": f"<p>{TEXT}</p>" + "<script></script>" * 3_000 + "<blockquote>Q</blockquote>" * 2_000,
    "answers in answers": "<div><h3>Why?</h3><div hidden>x" * 3_300,
    "questions of many pieces": "<div><p>" + "<b>w</b>" * 9_000 + "?</p>" + "<p hidden>x</p>" * 2_000,
    "a page in a page that a script shows": f"<div hidden>{TEXT}" * 330,
}


@pytest.mark.parametrize("name", DEAR)
def test_no_page_costs_out_of_proportion(name):
    began = time.process_time()
    page = parse_html(DEAR[name], URL, hidden=True, article=True)
    assert time.process_time() - began < 4
    assert max(len(page.markdown), len(page.article)) < 45 * len(DEAR[name])


PIECES = ("<p> <div> </div> <ul> <ol> <li> </ul> <table> <tr> <td> </table> <b> </b> <i> <a> </a> <h2> </h2> <nav> "
          "<blockquote> </blockquote> <pre> <math> <mrow> <col> <svg> <title> <hr> <br> <footer> <article> <section> <form> "
          "<select> <option> <button> <sup> <template> "
          "<main> <figure> <font> <nobr> <dl> <dt> <dd> <ruby> <rt> <!doctype> <!--x--> x").split() + [
    "<a href=#s>", "<a href=/p>p</a>", "<p hidden>", "<div style='visibility:hidden'>", "<b style='visibility:visible'>",
    "<div class='ad card'>",
    "<div itemscope itemtype=https://schema.org/Product>", "<b itemprop=name>", "<meta name=robots content=x>", "<img src=a.png>",
    "<link rel=alternate hreflang=de href=/d>", "<script type=application/ld+json>{\"@type\":\"Thing\"}</script>",
    " a word ", "```", "\n# ",
    "<figcaption>", "<div class=byline>", "<h1>", "<time>", f"<p>{TEXT}</p>"]


@pytest.mark.parametrize("seed", range(6))
def test_no_mixture_of_tags_costs_out_of_proportion(seed):
    """Random units of one to four pieces, repeated: this is how most of the pages above were found."""
    rng = random.Random(seed)
    for _ in range(12):
        first, unit = ("".join(rng.choices(PIECES, k=rng.randint(*size))) for size in ((0, 3), (1, 4)))
        html = first + unit * (60_000 // len(unit))
        began = time.process_time()
        page = parse_html(html, URL, hidden=True, article=True)
        assert time.process_time() - began < 3 and max(len(page.markdown), len(page.article)) < 45 * len(html), (first, unit)


@pytest.mark.parametrize("html, base", [
    (f'<base href="{LONG}"><main>' + "<a href=1>x</a>" * 14_000, URL),
    ("<main>" + "<a href=1>x</a>" * 14_000, LONG),
    ("<main>" + "<img src=1>" * 18_000, LONG),
    ("<link rel=alternate hreflang=de href=1>" * 5_000, LONG)], ids=["base", "links", "images", "languages"])
def test_a_long_address_of_a_page_is_not_repeated_without_end(html, base):
    """200 KB of short links made 100 MB."""
    page = parse_html(html, base)
    most = MAX_LENGTHENED + 20 * len(html)
    assert len(page.markdown) < most
    written = [x["url"] for x in page.links] + [x["src"] for x in page.images] + [x["href"] for x in page.hreflang]
    assert sum(map(len, written)) < most
    assert (page.links or page.images or page.hreflang)[0]            # those that came first have theirs


def test_a_long_address_leaves_the_links_of_a_real_page_alone():
    html = "<main>" + "".join(f'<p><a href="note-{i}">Note {i}</a></p>' for i in range(1_500))
    page = parse_html(html, "https://a.test/" + "path/" * 200)
    assert len(page.links) == 1_500 and page.markdown.count("](https://a.test/path/") == 1_500


def test_a_page_has_only_so_many_elements(monkeypatch):
    """5 MB of <p> took more than a gigabyte. What stands before the limit is read."""
    monkeypatch.setattr(tree, "MAX_ELEMENTS", 1_000)
    for unit in ("<p>x", "<p><b>x</b></p>", "<svg><p>x</p></svg>", "<noscript><p>x</p></noscript>", "<table><tr><td>x</table>"):
        root = build_tree(f"<p>{TEXT}</p>" + unit * 5_000)
        assert sum(1 for _ in root.iter()) <= 1_002 and TEXT.strip() in root.text()


# --- stopping --------------------------------------------------------------------------------------------------------

class Stop(BaseException):
    pass


def after(calls):
    left = [calls]

    def check():
        left[0] -= 1
        if left[0] < 0:
            raise Stop
    return check


@pytest.mark.parametrize("calls", [0, 1, 5, 20, 60])
def test_reading_a_page_can_be_broken_off(calls):
    html = f"<body><p>{TEXT}</p>" + "<div><p>a <a href=/b>b</a></p><ul><li hidden>c</li></ul></div>" * 12_000
    with stoppable(after(calls)), pytest.raises(Stop):
        parse_html(html, URL, hidden=True, article=True)


def test_only_the_work_of_a_run_is_broken_off():
    pause()                                             # nobody is there to be asked
    with stoppable(after(0)):
        with stoppable(after(10)):                      # a run that this run has called
            pause()
        with pytest.raises(Stop):
            pause()
        other = threading.Thread(target=pause)          # another run in another thread
        other.start()
        other.join()
    pause()


HUGE = "<body>" + "<div><p>word <a href=/b>b</a></p><ul><li>c</li></ul></div>" * 60_000


@pytest.mark.parametrize("actor, more", [("read-page", {}), ("website-content-crawler", {"maxConcurrency": 1}),
                                         ("website-content-crawler", {"maxConcurrency": 4})])
def test_a_run_ends_in_the_middle_of_a_page(site, storage, actor, more):
    """The limit of a run held only between two pages: one page went on for a minute."""
    site.signals["/signals/huge"] = (HUGE, None, None)
    began = time.monotonic()
    rec = run_actor(actor, {"startUrls": [site.base + "/signals/huge"], "minIntervalSecs": 0, **more}, storage,
                    allow_loopback=True, options={"timeoutSecs": 1})
    assert rec["status"] == "TIMED-OUT" and rec["itemCount"] == 0
    assert time.monotonic() - began < 4


def test_an_aborted_run_ends_in_the_middle_of_a_page(site, storage):
    site.signals["/signals/huge"] = (HUGE, None, None)
    stop = threading.Event()
    threading.Timer(1, stop.set).start()
    began = time.monotonic()
    rec = run_actor("read-page", {"startUrls": [site.base + "/signals/huge"], "minIntervalSecs": 0}, storage, allow_loopback=True,
                    abort_event=stop)
    assert rec["status"] == "ABORTED" and time.monotonic() - began < 4


# --- numbers and data nobody expects ----------------------------------------------------------------------------------

def test_a_number_too_long_for_a_character_costs_nothing_else():
    """html.unescape() raises on a reference of more than 4,300 digits: the rest of the page was lost."""
    page = parse_html(f"<title>T&#{'9' * 5000};</title><main><h1 title='&#x{'f' * 9000};'>Title</h1>"
                      f"<p>&#{'1' * 5000};{TEXT}", URL)
    assert page.title.startswith("T") and page.headings["h1"] == ["Title"] and TEXT.strip() in page.markdown


@pytest.mark.parametrize("raw", ["[" * 101 + "]" * 101, '{"a":' * 101 + "1" + "}" * 101, "[" * 200_000, "nonsense"])
def test_data_that_nobody_can_write_out_again_is_an_error_of_the_page(raw):
    with pytest.raises(ValueError):
        read_jsonld(raw)
    page = parse_html(f'<script type="application/ld+json">{raw}</script>'
                      '<script type="application/ld+json">{"@type":"Book"}</script>', URL)
    assert page.jsonld == [{"@type": "Book"}] and page.jsonld_errors == 1 and page.jsonld_types == ["Book"]


def test_data_as_deep_as_real_pages_have_it_is_kept():
    raw = '{"a":' * 60 + "1" + "}" * 60
    assert len(parse_html(f'<script type="application/ld+json">{raw}</script>', URL).jsonld) == 1
