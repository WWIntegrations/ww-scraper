"""Parts of a page that React and Next.js send after the rest, in an element that is hidden, with a line of script that puts
them in their place. They are read where a visitor sees them, and nothing is moved that no such line asks for. Offline."""
import time

import pytest

from test_tree import shape
from ww_scraper.extract import parse_html
from ww_scraper.late import SIGN
from ww_scraper.tree import build_tree

URL = "https://e.org/a"
PLACE = '<!--$?--><template id="{0}B:{1}"></template><p>Loading...</p><!--/$-->'


def part(n, body, prefix=""):
    return f'<div hidden id="{prefix}S:{n}">{body}</div><script>$RC("{prefix}B:{n}","{prefix}S:{n}")</script>'


def place(n, prefix=""):
    return PLACE.format(prefix, n)


def read(body, **kw):
    return parse_html(f"<!doctype html><html><body>{body}</body></html>", URL, hidden=True, **kw)


@pytest.mark.parametrize("prefix", ["", "shop-", ":R1:"])
def test_a_late_part_stands_where_it_belongs(prefix):
    page = read(f"<header><h1>Owls</h1></header><main>{place(0, prefix)}</main><footer>Imprint</footer>"
                + part(0, "<h2>Barn owl</h2><p>It hunts at night.</p>", prefix))
    assert page.markdown == "## Barn owl\n\nIt hunts at night."
    assert page.hidden_text == "" and page.hidden_by == [] and not page.shown_by_script


def test_the_tree_is_the_one_visitors_get():
    source = f"<main><p>a</p>{place(0)}<p>z</p></main><p>end</p>" + part(0, "<p>b</p><p>c</p>")
    got = build_tree(source)
    assert shape(got).startswith("main(p(a) p(b) p(c) p(z)) p(end) div() script(")
    main = got.find(lambda n: n.tag == "main")
    assert all(c.parent is main for c in main.children) and not [n for n in got.iter() if n.tag == SIGN]


def test_parts_inside_of_parts():
    page = read(f"<main><p>one</p>{place(0)}<p>six</p></main>"
                + f'<div hidden id="S:0"><p>two</p>{place(1)}<template id="P:5"></template></div>'
                + '<div hidden id="S:5"><p>five</p></div><script>$RS("S:5","P:5")</script>'
                + '<script>$RC("B:0","S:0")</script>'
                + '<div hidden id="S:1"><p>three</p><p>four</p></div>'
                + '<script>$RR("B:1","S:1",[["/a.css","high"]])</script>')
    assert page.markdown.split() == ["one", "two", "three", "four", "five", "six"]


def test_rows_of_a_table():
    page = read('<main><h1>Prices</h1><table><tbody><tr><td>a</td><td>1</td></tr><!--$?--><template id="B:0"></template><!--/$-->'
                '<tr><td>c</td><td>3</td></tr></tbody></table></main>'
                '<table hidden><tbody id="S:0"><tr><td>b</td><td>2</td></tr></tbody></table><script>$RC("B:0","S:0")</script>')
    assert [line.split(" | ")[0].strip("| ") for line in page.markdown.splitlines() if "---" not in line][-3:] == ["a", "b", "c"]


@pytest.mark.parametrize("line", [
    "", "<p>$RC(\"B:0\",\"S:0\")</p>", "<!-- $RC(\"B:0\",\"S:0\") -->",
    "<script type=application/json>$RC(\"B:0\",\"S:0\")</script>",
    "<script>$RX(\"B:0\",\"\")</script>", "<script>$RC(\"B:7\",\"S:0\")</script>", "<script>$RC(\"B:0\",\"S:7\")</script>",
    "<template><script>$RC(\"B:0\",\"S:0\")</script></template>", "<noscript><script>$RC(\"B:0\",\"S:0\")</script></noscript>"])
def test_what_no_line_of_script_asks_for_stays_hidden(line):
    page = read(f"<main><p>Owls hunt at night.</p>{place(0)}</main><div hidden id='S:0'><p>SECRET</p></div>{line}")
    assert "SECRET" not in page.markdown and "Loading" in page.markdown


def test_only_a_place_kept_for_it_takes_a_part():
    """An element that is no <template> is not a place, and a <template> is no part."""
    page = read("<main><p>Owls.</p><p id='B:0'>stays</p></main><div hidden id='S:0'>SECRET</div>"
                "<script>$RC(\"B:0\",\"S:0\")</script>")
    assert "stays" in page.markdown and "SECRET" not in page.markdown
    page = read(f"<main><p>Owls.</p>{place(0)}</main><template id='S:0'>SECRET</template><script>$RC(\"B:0\",\"S:0\")</script>")
    assert "Loading" in page.markdown and "SECRET" not in page.markdown


def test_what_was_there_until_then_goes_and_the_rest_stays():
    page = read("<main><!--$--><p>one</p><!--/$--><!--$?--><template id='B:0'></template><p>Wait</p>"
                "<!--$--><p>Wait more</p><!--/$-->"
                "<!--/$--><p>three</p></main>" + part(0, "<p>two</p>"))
    assert page.markdown.split() == ["one", "two", "three"]
    page = read("<main><p>one</p><template id='B:0'></template><p>three</p></main>" + part(0, "<p>two</p>"))    # no signs
    assert page.markdown.split() == ["one", "two", "three"]


def test_a_part_comes_once():
    page = read(f"<main>{place(0)}<template id='B:1'></template></main>" + part(0, "<p>once</p>")
                + '<script>$RC("B:1","S:0")</script>')
    assert page.markdown == "once"


def test_parts_that_hold_the_places_of_each_other_end():
    page = read("<main><p>Owls.</p></main><div hidden id='S:0'>a<template id='B:1'></template></div>"
                "<div hidden id='S:1'>b<template id='B:0'></template></div>"
                "<div hidden id='S:2'>c<template id='B:2'></template></div>"
                "<script>$RC(\"B:0\",\"S:0\");$RC(\"B:1\",\"S:1\");$RC(\"B:2\",\"S:2\")</script>")
    assert page.markdown == "Owls."


def test_the_text_without_hidden_parts_told_apart_is_in_order_too():
    source = f"<main><p>one</p>{place(0)}<p>three</p></main>" + part(0, "<p>two</p>")
    assert parse_html(source, URL).markdown.split() == ["one", "two", "three"]


def test_other_pages_keep_their_comments_out_of_the_text():
    page = parse_html("<main><!--$--><p>one</p><!--/$--> two</main><script>$('#a')</script>", URL)
    assert page.markdown.split() == ["one", "two"]


@pytest.mark.parametrize("many", [
    lambda n: "<main>" + "".join(map(place, range(n))) + "</main>" + "".join(part(i, "<p>x</p>") for i in range(n)),
    lambda n: f"<main>{place(0)}</main>" + "".join(part(i, f"<p>x</p>{place(i + 1)}") for i in range(n)),       # one in the other
    lambda n: "<main>" + "<!--$?-->" * n + '<template id="B:0"></template>' + "<!--/$-->" * n + "</main>" + part(0, "<p>x</p>"),
    lambda n: "<main>" + place(0) * n + "</main>" + part(0, "<p>x</p>") * n])
def test_many_parts_take_time_in_proportion(many):
    times = []
    for n in (700, 2800):
        source = many(n)
        t0 = time.process_time()
        page = read(source)
        times.append(time.process_time() - t0)
        assert "x" in page.markdown
    assert times[1] < 8 * times[0] + 0.3
