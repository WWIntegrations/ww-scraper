"""tree.py builds the tree a browser builds. The shapes below were taken from Chrome, and
test_tree_in_chrome.py checks that Chrome still gives them."""
import collections
import random
import time

import pytest

from ww_scraper.extract import _MD, parse_html, to_markdown
from ww_scraper.tree import MAX_TREE_DEPTH, Node, _TreeBuilder, build_tree, flatten

# html, head, body, tbody and colgroup stand for themselves in no shape: a page may leave them out
IMPLIED = ("html", "head", "body", "tbody", "colgroup")
SHAPES = {
    "<p>a<p>b": "p(a) p(b)",
    "<p>a<div>b</div>c</p>d": "p(a) div(b) c p() d",
    "<b>a<p>b</b>c</p>d": "b(a) p(b(b) c) d",
    "<a>a<div>b<a>c</a>d</div>e": "a(a) div(a(b) a(c) d) e",
    "<h1>a<h2>b</h1>c": "h1(a) h2(b) c",
    "<div>a</span></p>b</div>c": "div(a p() b) c",
    "<p>a</div>b": "p(ab)",
    "<p>a</body>b</html>c": "p(abc)",
    "<head><title>a</title><p>b</head>c": "title(a) p(bc)",
    "<DIV>a</dIv>b": "div(a) b",
    "<a href='>'>a</a>b": "a(a) b",
    # a slash closes nothing in HTML, and letters are compared as ASCII
    "<div/>a</div>b": "div(a) b",
    "<br/>a</br>b": "br() a br() b",
    "<image>a</image>b": "img() ab",
    "<lin\u212a>a</lin\u212a>b": "lin\u212a(a) b",
    # lists
    "<ul><li>a<li>b<ul><li>c</ul>d<li>e</ul>f": "ul(li(a) li(b ul(li(c)) d) li(e)) f",
    "<ul><li><div>a<li>b</ul>c": "ul(li(div(a)) li(b)) c",
    "<li>a<ul></li>b</ul>c": "li(a ul(b) c)",
    "<dl><dt>a<dd>b<dt>c</dl>d": "dl(dt(a) dd(b) dt(c)) d",
    "<menu><li>a<dd>b</menu>c": "menu(li(a dd(b))) c",
    "<ruby>a<rt>b<rp>c<rt>d</ruby>e": "ruby(a rt(b) rp(c) rt(d)) e",
    # tables: what does not belong into one stands before it
    "<table><tr><td>a</td></tr>b</table>c": "b table(tr(td(a))) c",
    "<table><td>a<td>b<tr><td>c</table>d": "table(tr(td(a) td(b)) tr(td(c))) d",
    "<table><b>a<tr><td>b</table>c": "b(a) table(tr(td(b))) b(c)",
    "<table><td><table><td>a</table>b</table>c": "table(tr(td(table(tr(td(a))) b))) c",
    "<table><tr><p>a</tr></table>b": "p(a) table(tr()) b",
    "<table><form>a<tr><td>b</form>c</table>d": "a table(form() tr(td(bc))) d",
    "<table><caption>a<tr><td>b": "table(caption(a) tr(td(b)))",
    "<table><tbody><tr><th>a<tfoot><td>b</table>c": "table(tr(th(a)) tfoot(tr(td(b)))) c",
    "<table><colgroup><col>a<tr><td>b": "a table(col() tr(td(b)))",
    "<table><em><colgroup></br>a": "em() em(br() a) table()", "<table><colgroup></p>a": "p() a table()",
    "<p><table><td>a</table>b": "p() table(tr(td(a))) b",
    # forms
    "<select><option>a<option>b<div>c</select>d": "select(option(a) option(b div(c))) d",
    "<select>a<select>b": "select(a) b",
    "<select><optgroup>a<option>b<optgroup>c</select>d": "select(optgroup(a option(b)) optgroup(c)) d",
    "<select>a<input>b": "select(a) input() b",
    "<form>a<form>b</form>c</form>d": "form(ab) cd",
    "<form>a<div>b</form>c</div>d": "form(a div(bc)) d",
    "<button>a<button>b</button>c": "button(a) button(b) c",
    # formatting that is closed too late is opened again
    "<nobr>a<nobr>b</nobr>c": "nobr(a) nobr(b) c",
    "<font color=red>a<p>b</font>c</p>d": "font(a) p(font(b) c) d",
    "<p><b><b><b><b>a<p>b": "p(b(b(b(b(a))))) p(b(b(b(b))))",
    "<b><i>a</b>b</i>c": "b(i(a)) i(b) c",
    "<b>a<table><tr><td>b</b>c</table>d": "b(a table(tr(td(bc))) d)",
    "<i>a<div>b</i>c</div>d": "i(a) div(i(b) c) d",
    "<object>a<p>b</object>c": "object(a p(b)) c",
    "<b>a<marquee>b</b>c</marquee>d": "b(a marquee(bc) d)",
    "<applet><li>a</applet><li>b": "applet(li(a)) li(b)",
    # text that is not read as tags
    "<title>a<b></title>b": "title(a<b>) b",
    "<textarea>\na</b></textarea>b": "textarea(a</b>) b",
    "<xmp>a<b></xmp>b": "xmp(a<b>) b",
    "<style>a</b></style>b": "style(a</b>) b",
    "<iframe>a<b></iframe>b": "iframe(a<b>) b",
    "<script><!--<script>a</script>b--></script>c": "script(<!--<script>a</script>b-->) c",
    "<script><!--a</script>b": "script(<!--a) b",
    "<!--a-->b<!-->c<!--->d<!--e--!>f": "bcdf",
    "<![CDATA[a]]>b": "b",
    "a<?php b ?>c": "ac",
    "<template><td>a</td></template>b": "template(td(a)) b",
    "<table><template><td>a</template><tr><td>b</table>c": "table(template(td(a)) tr(td(b))) c",
    "<frameset><frame>a</frameset>b": "frameset(frame())",
    "a<frameset>b": "ab",
    # drawings and formulas have rules of their own, and HTML inside them the usual ones
    "<svg><g/>a</svg>b": "svg(g() a) b",
    "<svg><p>a</svg>b": "svg() p(ab)",
    "<svg><font>a</font><font color=red>b</svg>c": "svg(font(a)) font(bc)",
    "<svg><foreignObject><p>a</svg>b": "svg(foreignobject(p(ab)))",
    "<svg><title><b>a</svg>b": "svg(title(b(ab)))",
    "<svg><![CDATA[a<b>]]></svg>b": "svg(a<b>) b",
    "<svg><style>a<b>c</style></svg>d": "svg(style(a)) b(cd)",
    "<svg><a>a</p>b</a></svg>c": "svg(a(a)) p() bc",
    "<svg><desc><div>a</svg></div>b": "svg(desc(div(a) b))",
    "<math><mi><p>a</mi></math>b": "math(mi(p(ab)))",
    "<math><mi><mglyph>a</mglyph></mi></math>b": "math(mi(mglyph(a))) b",
    "<math><annotation-xml><p>a</math>b": "math(annotation-xml()) p(ab)",
    "<math><annotation-xml encoding=text/html><p>a</math>b": "math(annotation-xml(p(ab)))",
}


def shape(n) -> str:
    """tag(what stands in it): texts that follow each other are one."""
    out = []

    def walk(node):
        for c in node.children:
            if isinstance(c, str):
                if out and isinstance(out[-1], list):
                    out[-1].append(c)
                else:
                    out.append([c])
            elif c.tag in IMPLIED:
                walk(c)
            else:
                out.append(f"{c.tag}({shape(c)})")
    walk(n)
    return " ".join(filter(None, ("".join(part).strip() if isinstance(part, list) else part for part in out)))


def tree(source):
    b = _TreeBuilder()
    b.read(source)
    return b.root


@pytest.mark.parametrize("source", SHAPES)
def test_the_tree_is_that_of_a_browser(source):
    assert shape(tree("<!doctype html>" + source)) == SHAPES[source]


def test_a_table_closes_no_paragraph_in_an_old_page():
    assert shape(build_tree("<p>a<table><td>b</table>c", flat=False)) == "p(a table(tr(td(b))) c)"
    assert shape(build_tree("<!doctype html><p>a<table><td>b</table>c", flat=False)) == "p(a) table(tr(td(b))) c"


def test_xhtml_is_read_as_it_is_written():
    source = "<html xmlns='http://www.w3.org/1999/xhtml'><p>a<div/>b<p>c</p></p><title/>d<![CDATA[<e>]]></html>"
    assert shape(build_tree(source, xml=True, flat=False)) == "p(a div() b p(c)) title() d<e>"


def soup(rnd, pieces) -> str:
    return "".join(rnd.choice(pieces) for _ in range(rnd.randint(1, 60)))


def test_no_page_stops_the_reader():
    """read() keeps what it has when something goes wrong; nothing may go wrong."""
    tags = ("a b i p div span li ul table tr td tbody caption col form button select option input svg g math mi annotation-xml "
            "foreignObject title script style template noscript frameset frame body html head pre font nobr marquee object").split()
    pieces = [f"<{t}>" for t in tags] + [f"</{t}>" for t in tags] + [f"<{t} style='display:none' x/>" for t in tags] + [
        "a", " ", "\n", "\0", "&amp;", "&#0;", "&#xD800;", "<!--", "-->", "<![CDATA[", "]]>", "<!", "<?", "</", "<", ">", "'", '"', "=", "/",
        "<!doctype html>", "\u212a", "<p x='", "<plaintext>", "</html>", "</body>", "<!DOCTYPE", "<a href=", "&", "&notit;", "<svg", "\ud800"]
    rnd = random.Random(7)
    for _ in range(4000):
        source = soup(rnd, pieces)
        for xml in (False, True):
            _TreeBuilder(xml).parse(source)
        parse_html(source, "https://a.test/", hidden=True)


@pytest.mark.parametrize("source", [
    "<b>" * 3000 + "<p>" * 3000 + "x" + "</b>" * 3000, "<a><p>" * 20_000, "<table><b>" * 20_000, "<font color=1><p>" * 20_000 + "</font>" * 20_000,
    "".join(f"<font color={i}>" for i in range(20_000)) + "<p>x" * 200, "<li>" * 100_000, "<select><option>" * 50_000, "<div>" * 200_000,
    "<svg><g>" * 50_000 + "</p>" * 50_000, "<table><tr><td>" * 50_000, "<table>x" * 50_000, "<ruby><rt>" * 50_000, "<form><div></form>" * 50_000,
    "<b><button>" * 30_000 + "</b>" * 30_000, "<script><!--<script>" * 50_000, "<template><td>" * 50_000, "</nobr><nobr><div>" * 30_000,
    ("<noscript>" + "<b><p>" * 2500 + "</b>" * 2500 + "</noscript>") * 60, "<table><caption><math><tr><td><mi>" * 60,
    "<table><caption>" * 100, "<math><semantics><mtable><mtr><mtd>" * 60 + "<mi>x"])
def test_a_hostile_page_costs_seconds_at_most(source):
    for xml in (False, True):
        t = time.process_time()             # a busy machine does not fail this
        parse_html(source, "https://a.test/", hidden=True, xml=xml)
        assert time.process_time() - t < 40


def test_no_element_is_written_twice(monkeypatch):
    """What is written twice at every level is written 2 ** depth times."""
    counts, alive = collections.Counter(), []           # alive: no id is given to a second element
    for name, group in {"node": "node", "inline": "content", "blocks": "content", "table": "table", "list": "list",
                        "formula": "formula", "as_written": "code"}.items():
        def counted(self, n, *args, _real=getattr(_MD, name), _group=group, **kw):
            counts[_group, id(n)] += isinstance(n, Node)
            alive.append(n)
            return _real(self, n, *args, **kw)
        monkeypatch.setattr(_MD, name, counted)
    rnd = random.Random(5)
    tags = ("table caption tr td tbody th ul ol li dl dd p div a b i span code pre blockquote h2 math mrow mi mtext mtable mtr mtd msup mfrac "
            "semantics svg title form details summary figure img br").split()
    for _ in range(3000):
        source = "".join(f"<{t}>{rnd.choice(['', 'x '])}" for t in rnd.choices(rnd.sample(tags, rnd.randint(2, 6)), k=rnd.randint(2, 40)))
        for xml in (False, True):
            to_markdown(build_tree(source, xml), "https://a.test/")
            assert max(counts.values(), default=0) <= 1, source
            counts.clear()
            alive.clear()


def test_hidden_text_stays_hidden_when_the_work_runs_out():
    """Past a limit no real page comes near, reading stops: what was hidden before is not shown by it."""
    many = "".join(f"<font color={i}>" for i in range(20_000))
    for source in ("<div hidden><b>" + many + "<p>SECRET</p>" * 400 + "</div>",
                   "<b><p hidden>" * 3000 + "</b>" * 3000 + "SECRET", "<div style='display:none'>" + "<b><p>" * 4000 + "</b>" * 4000 + "SECRET"):
        assert "SECRET" not in parse_html("<main><p>shown</p>" + source + "</main>", "https://a.test/", hidden=True).markdown


def test_no_text_is_lost():
    """Whatever the tags: what stands on the page stands in the text, once."""
    tags = ("p div section ul ol li dl dt dd blockquote h1 h2 pre address figure menu dir details summary span b i a em code small u font "
            "label sub tt table tr td th tbody thead caption col colgroup fieldset legend ruby rt br hr img custom-tag object").split()
    rnd = random.Random(11)
    for n in range(3000):
        deep, out = rnd.random() < .2, ["<!doctype html>"]
        pool = [t for t in tags if t != "object"]
        for k in range(rnd.randint(2, 25)):
            tag = rnd.choice(pool)
            out.append(f"<{tag}>" * (rnd.choice((1, 1, 60)) if deep else 1) if rnd.random() < .6 else f"</{tag}>")
            out.append(f"T{k}x " if rnd.random() < .6 else "")
        source = "".join(out)
        words = [w for w in source.replace("<", " <").replace(">", "> ").split() if w[0] == "T"]
        for hidden in (False, True):
            text = parse_html(source, "https://a.test/", hidden=hidden).markdown
            assert sorted(w for w in words if text.count(w) != 1) == [], source


@pytest.mark.parametrize("source", [
    "<math><semantics><mi {hide}>a</mi><mtext>SECRET</mtext></semantics></math>",
    "<math><maction><mi>a</mi><mi>SECRET</mi></maction></math>",
    "<math><semantics><mi>a</mi><annotation>SECRET</annotation></semantics>SECRET<mrow>SECRET</mrow></math>",
    "<math><mphantom><mtext>SECRET</mtext></mphantom></math>",
    "<math><svg><mrow {hide}><mi>SECRET</mi></mrow></svg></math>",
    "<h2>a<svg><title>SECRET</title></svg></h2>",
    "<form><p>a</p><template>SECRET</template><nav>SECRET</nav><svg><title>SECRET</title></svg><button>SECRET</button></form>"])
@pytest.mark.parametrize("deep", [0, 150, 156, 158, 159, 160, 161, 200])
def test_what_no_browser_draws_is_not_shown_at_any_depth(source, deep):
    source = source.replace("{hide}", "style='display:none'")
    for page in ("<div>" * deep + source, "<form>" + "<div>" * deep + source.replace("form>", "div>")):
        for xml in (False, True):
            got = parse_html("<h1>shown</h1>" + page, "https://a.test/", hidden=True, xml=xml)
            assert "SECRET" not in got.markdown + str(got.headings) and "shown" in got.markdown


def test_elements_with_a_name_from_mathml_are_ordinary_outside_of_it():
    page = parse_html("<p><annotation>a</annotation> <semantics><i>b</i><i>c</i></semantics> <math><mtext><annotation>d</annotation></mtext>"
                      "<mtable><mtr><mtd>e<mi>f</mi></mtd></mtr>g</mtable></math></p>", "https://a.test/")
    assert page.markdown == "a *b**c* d[ef; g]"


@pytest.mark.parametrize("source", [
    "<p>shown</p><noscript><body><p>SECRET</p>", "<p>shown</p><noscript><html><body hidden><main>SECRET</main></noscript>",
    "<p>shown</p><noscript></template><main>SECRET</main></noscript>", "<p>shown</p><template><body><main>SECRET</main></template>",
    "<p>shown</p><svg><desc><main>SECRET</main></desc></svg>", "<noscript><frameset><frame></noscript><p>shown</p>"])
def test_the_content_of_a_page_is_never_looked_for_in_what_it_does_not_show(source):
    for xml in (False, True):
        for hidden in (False, True):
            assert parse_html(source, "https://a.test/", hidden=hidden, xml=xml).markdown == "shown"


def test_deep_elements_are_dissolved_into_the_one_above_them():
    root = build_tree("<div>" * 300 + "<p>a</p><nav>b</nav><script>c</script><img src=x>" + "</div>" * 300, flat=False)
    assert flatten(root)

    def depth(n):
        return 0 if n.parent is None else 1 + depth(n.parent)
    nodes = list(root.iter())
    assert max(map(depth, nodes)) <= MAX_TREE_DEPTH + 1
    assert [n.tag for n in nodes if n.tag not in ("div", "#root")] == ["nav", "script", "img"]
    assert all(c.parent is n for n in nodes for c in n.children if isinstance(c, Node))
    before = shape(root)
    flatten(root)
    assert shape(root) == before and "a" in before
