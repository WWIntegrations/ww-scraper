"""HTML -> Markdown and metadata extraction - offline."""
import pytest

from ww_scraper.extract import parse_html

HTML = """<!doctype html><html lang="en"><head>
<title> Hello  World </title>
<meta name="description" content="Desc here">
<meta name="robots" content="noindex, nofollow">
<meta property="og:title" content="OG T"><meta property="og:image" content="/i.png">
<link rel="canonical" href="/canon">
<link rel="alternate" hreflang="de" href="https://ex.com/de">
<script type="application/ld+json">{"@type":["Article","NewsArticle"]}</script>
<script type="application/ld+json">{broken</script>
</head><body>
<nav><a href="/menu">Menu</a></nav>
<main><h1>Title</h1><h2>Sub</h2><h3>Deep</h3>
<p>Para with <em>em</em>, <code>x=1</code> and <a href="rel/page">a link</a>.
<p>Second para
<ul><li>one<li>two<ol><li>inner</li></ol></ul>
<table><thead><tr><th>A<th>B|C</thead><tbody><tr><td>1<td>2</tbody></table>
<pre><code class="language-js">let a = 1;
  indented();</code></pre>
<blockquote>quote line</blockquote>
<img src="/p.jpg" alt="pic"><img src="/q.jpg">
<a href="javascript:evil()">bad</a>
</main>
<aside>side</aside><footer>foot</footer><script>alert(1)</script><style>.x{}</style>
</body></html>"""


def test_metadata():
    p = parse_html(HTML, "https://ex.com/dir/index.html")
    assert p.title == "Hello World"
    assert p.description == "Desc here"
    assert p.lang == "en"
    assert p.canonical == "https://ex.com/canon"
    assert p.og == {"og:title": "OG T", "og:image": "/i.png"}
    assert p.hreflang == [{"hreflang": "de", "href": "https://ex.com/de"}]
    assert p.jsonld_types == ["Article", "NewsArticle"] and p.jsonld_errors == 1
    assert p.headings == {"h1": ["Title"], "h2": ["Sub"], "h3": ["Deep"]}
    assert p.noindex and p.nofollow
    urls = [l["url"] for l in p.links]
    assert "https://ex.com/dir/rel/page" in urls and "https://ex.com/menu" in urls
    assert not any(u.startswith("javascript") for u in urls)
    assert p.images == [{"src": "https://ex.com/p.jpg", "alt": "pic"},
                        {"src": "https://ex.com/q.jpg", "alt": None}]


def test_markdown_main_content():
    md = parse_html(HTML, "https://ex.com/dir/index.html").markdown
    assert md.startswith("# Title")
    assert "## Sub" in md and "### Deep" in md
    assert "Para with *em*, `x=1` and [a link](https://ex.com/dir/rel/page)." in md
    assert "- one\n- two\n  1. inner" in md
    assert "| A | B\\|C |\n| --- | --- |\n| 1 | 2 |" in md
    assert "```js\nlet a = 1;\n  indented();\n```" in md
    assert "> quote line" in md
    assert "![pic](https://ex.com/p.jpg)" in md
    for gone in ("Menu", "side", "foot", "alert", ".x{}", "javascript"):
        assert gone not in md


def test_fallbacks_article_and_body_and_base():
    p = parse_html("<html><body><header><h1>Site</h1></header><article><h1>A</h1><p>t</p>"
                   "</article></body></html>", "https://ex.com/")
    assert p.markdown == "# A\n\nt"
    p = parse_html("<base href='https://cdn.ex.com/x/'><p>plain <a href='y'>y</a></p>",
                   "https://ex.com/")
    assert p.markdown == "plain [y](https://cdn.ex.com/x/y)"
    assert p.word_count == 2


def test_malformed_html_does_not_crash():
    p = parse_html("<div><p>open <b>bold <i>both</div></span><td>cell", "https://ex.com/")
    assert "open" in p.markdown and "bold" in p.markdown


def test_listing_of_articles_keeps_every_item_not_only_the_first():
    items = "".join(f'<li><article class="product_pod"><h3><a href="/b{i}">Book {i}</a></h3>'
                    f'<p class="price">£{i}.00</p></article></li>' for i in range(1, 6))
    html = f"<html><body><nav>Menu</nav><div class='page'><h1>All products</h1><ol>{items}</ol></div></body></html>"
    md = parse_html(html, "https://shop.example/").markdown
    for i in range(1, 6):
        assert f"Book {i}" in md and f"£{i}.00" in md


def test_one_dominant_article_wins_over_teasers():
    body = "<p>" + "Long body sentence. " * 60 + "</p>"
    html = (f"<html><body><article><h1>Post</h1>{body}</article>"
            "<aside><article><h3>Related one</h3></article><article><h3>Related two</h3></article></aside></body></html>")
    md = parse_html(html, "https://blog.example/post").markdown
    assert md.startswith("# Post") and "Related one" not in md


SHARE_PAGE = """<html><head><title>Q&amp;amp;A: Likes &amp;amp; Hashtags</title>
<meta name="description" content="Tips &amp;amp; tricks"></head><body><main><article>
<h1>Q&amp;A</h1>
<div class="article-share"><a href="https://www.linkedin.com/shareArticle?url=x">LinkedIn</a>
<a href="#">Copy link</a></div>
<ul><li><a href="https://twitter.com/intent/tweet?url=x">Post</a></li>
<li><a href="https://www.facebook.com/sharer/sharer.php?u=x">Share</a></li></ul>
<p>Write to <a href="/cdn-cgi/l/email-protection#a1c4d9">[email&#160;protected]</a> today.</p>
<p>The market share of short video grew again this year, and the text goes on long enough
to be an article body.</p>
<div class="market-share"><p>Market share was 40 percent.</p></div>
</article></main></body></html>"""


def test_share_bars_and_obfuscated_email_links_are_dropped():
    p = parse_html(SHARE_PAGE, "https://e.com/a")
    md = p.markdown
    assert "shareArticle" not in md and "intent/tweet" not in md and "sharer" not in md
    assert "email-protection" not in md and "Write to" in md
    assert "market share of short video" in md
    assert "Market share was 40 percent." in md           # a class name alone is not a share bar


def test_double_escaped_title_and_description_are_decoded():
    p = parse_html(SHARE_PAGE, "https://e.com/a")
    assert p.title == "Q&A: Likes & Hashtags"
    assert p.description == "Tips & tricks"


def test_share_check_stays_linear_on_deep_nesting():
    import time
    deep = "<div>" * 3000 + "<p>end</p>" + "</div>" * 3000   # deeper than the recursion limit
    t0 = time.process_time()
    p = parse_html("<html><body><main>" + deep + "</main></body></html>", "https://e.com/")
    assert "end" in p.markdown and time.process_time() - t0 < 5


def test_marks_stand_at_the_words():
    html = ("<main><p><b>Price: </b>12 EUR<i> net</i>, see <a href=/x> terms </a>and<b> </b>more <code> x  y </code>end.</p>"
            "<b><p>One.</p><p>Two.</p></b></main>")
    assert parse_html(html, "https://a.test/").markdown == (
        "**Price:** 12 EUR *net*, see [terms](https://a.test/x) and more `x y` end.\n\nOne.\n\nTwo.")


def test_a_link_around_a_card_is_one_link():
    card = "<a href=/p/1><div><img src=/1.png alt=Lamp></div>{}<p>Bends both ways.</p><p>19 EUR</p></a>"
    page = "<main><p>Lamps:</p>" + card.format("<h3>Desk lamp</h3>") + card.format("<div>Floor lamp</div>") + "</main>"
    assert parse_html(page, "https://a.test/").markdown.split("\n\n") == [
        "Lamps:", "![Lamp](https://a.test/1.png)", "### [Desk lamp](https://a.test/p/1)", "Bends both ways.", "19 EUR",
        "[![Lamp](https://a.test/1.png) Floor lamp Bends both ways. 19 EUR](https://a.test/p/1)"]


def test_formulas_can_be_read():
    root = ("<mfrac><mrow><mo>\u2212</mo><mi>b</mi><mo>\u00b1</mo><msqrt><msup><mi>b</mi><mn>2</mn></msup><mo>\u2212</mo><mn>4</mn><mi>a</mi>"
            "<mi>c</mi></msqrt></mrow><mrow><mn>2</mn><mo>&#x2062;</mo><mi>a</mi></mrow></mfrac>")
    tex = "<annotation encoding='application/x-tex'>x=\\frac{-b\\pm\\sqrt{b^2-4ac}}{2a}</annotation>"
    cases = {
        f"<semantics><mrow><mi>x</mi><mo>=</mo>{root}</mrow>{tex}</semantics>": "x = (\u2212b \u00b1 \u221a(b^2 \u2212 4ac))/(2a)",
        "<munderover><mo>\u2211</mo><mrow><mi>i</mi><mo>=</mo><mn>1</mn></mrow><mi>n</mi></munderover><msub><mi>a</mi><mi>i</mi></msub>"
        "<msup><mi>x</mi><mi>i</mi></msup>": "\u2211_(i = 1)^n a_i x^i",
        "<mi>sin</mi><mo>&#x2061;</mo><mi>x</mi><mo>+</mo><msup><mi>f</mi><mo>\u2032</mo></msup><mo>(</mo><mn>2</mn><mi>x</mi><mo>)</mo>":
            "sin x + f\u2032(2x)",
        "<mroot><mi>x</mi><mn>3</mn></mroot><mtext> if </mtext><mi>x</mi><mo>\u2265</mo><mn>0</mn>": "(x)^(1/3) if x \u2265 0",
        "<mo>(</mo><mtable><mtr><mtd><mn>1</mn></mtd><mtd><mn>0</mn></mtd></mtr><mtr><mtd><mn>0</mn></mtd><mtd><mn>1</mn></mtd></mtr></mtable>"
        "<mo>)</mo>": "([1, 0; 0, 1])",
        # what no browser draws is not in the text
        "SECRET<maction><mi>y</mi><mtext>SECRET</mtext></maction><mphantom><mtext>SECRET</mtext></mphantom>"
        "<annotation-xml encoding=text/html><p>SECRET</p></annotation-xml>": "y",
    }
    for source, text in cases.items():
        for wrap in ("{}", "<span class=katex><span class=katex-mathml>{}</span><span class=katex-html aria-hidden=true>SECRET</span></span>"):
            page = f"<main><p>So {wrap.format(f'<math>{source}</math>')} holds.</p><pre>{f'<math>{source}</math>'}</pre></main>"
            for hidden in (False, True):
                md = parse_html(page, "https://a.test/", hidden=hidden).markdown
                assert md.startswith(f"So {text} holds.") and "SECRET" not in md and "frac" not in md
    assert parse_html(f"<h1>Root of <math><semantics><mi>x</mi>{tex}</semantics></math></h1>", "https://a.test/").headings["h1"] == ["Root of x"]


def test_a_formula_in_a_formula_costs_no_more_than_its_length():
    import time
    t0 = time.process_time()
    parse_html("<main>" + "<math><mi>ab</mi><mi>cd" * 60 + "</main>", "https://a.test/")
    assert time.process_time() - t0 < 2


def test_every_caption_of_a_table_is_kept():
    md = parse_html("<main><table><caption>One</caption><caption>Two</caption><tr><td>a</table></main>", "https://a.test/").markdown
    assert md == "One\n\nTwo\n\n| a |\n| --- |"


def test_nested_tables_render_in_linear_time():
    import time
    t0 = time.process_time()
    p = parse_html("<html><body><main>" + "<table><tr><td>" * 50 + "deep" + "</main></body></html>",
                   "https://e.com/")
    assert "deep" in p.markdown and time.process_time() - t0 < 2


def test_nested_table_rows_stay_in_their_own_table():
    p = parse_html("<html><body><main><table><tr><td>outer</td><td><table><tr><td>inner</td>"
                   "</tr></table></td></tr></table></main></body></html>", "https://e.com/")
    assert p.markdown.count("| outer |") == 1 and p.markdown.count("inner") == 1


def test_robots_directives_count_per_meta_element():
    two = "<meta name=robots content='{}'><meta name=' Robots' content='{}'><p>x</p>"
    assert parse_html(two.format("otherbot: nofollow", "noindex"), "https://a.test/").noindex
    page = parse_html(two.format("otherbot: noindex", "nofollow"), "https://a.test/")
    assert page.nofollow and not page.noindex and page.robots == "otherbot: noindex,nofollow"


@pytest.mark.parametrize("html, text", [
    ("<ol start=3><li>a<li>b<li value=9>c<li>d</ol>", "3. a\n4. b\n9. c\n10. d"),
    ("<ol reversed><li>a<li>b<li>c</ol>", "3. a\n2. b\n1. c"),
    ("<ol start='\u00b2'><li>a</ol>", "1. a"),                      # a digit for str, no number for int()
    ("<ol start=99999999999><li value=x>a</ol>", "1. a"),
    ("<ul><li>one<ul><li>two<ol><li>three</ol></ul><li>four</ul>", "- one\n  - two\n    1. three\n- four"),
    ("<ol><li>one<ul><li>inner</ul>more<li>two</ol>", "1. one\n   - inner\n   more\n2. two"),
    ("<ul>loose<li>a</li>between<li>b</ul>", "loose\n- a\n  between\n- b"),
    ("<ol><li>run<pre>if x:\n    y\n\nz</pre><li>two</ol>", "1. run\n   ```\n   if x:\n       y\n\n   z\n   ```\n2. two"),
    ("<blockquote><p>a<pre>b\n  c</pre></blockquote>", "> a\n>\n> ```\n> b\n>   c\n> ```"),
    ("<blockquote>a<blockquote>b</blockquote>c</blockquote>", "> a\n>\n> > b\n>\n> c"),
    ("<blockquote><ul><li>a<li>b</ul></blockquote>", "> - a\n> - b"),
    ("<a href=/x><ul><li>a<li>b</ul></a>", "- a\n- b"),
    ("<b><ul><li>a<li>b</ul></b>", "- a\n- b"),
    ("<table><tr><td>a<td>b<td>c<tr><td>1</table>", "| a | b | c |\n| --- | --- | --- |\n| 1 | | |"),
    ("<table><tr><td>a | b<td><table><tr><td>c | d<td>e</table></table>",
     "| a \\| b | \\| c \\| d \\| e \\| \\| --- \\| --- \\| |\n| --- | --- |"),
    ("<table><tr><td><ul><li>a<li>b</ul></table>", "| - a - b |\n| --- |"),
])
def test_lists_quotes_tables_and_code_in_each_other(html, text):
    """Markdown has a place for every one of them: under the marker of an item, behind the mark of a quote."""
    page = parse_html(f"<main><p>{'Some words to read. ' * 9}</p>{html}</main>", "https://a.test/")
    assert page.markdown.partition("\n\n")[2] == text


def test_what_is_nested_very_deep_is_written_once_and_not_indented_without_end():
    for tag, item in (("ul", "<li>"), ("ol", "<li>"), ("blockquote", "")):
        page = parse_html(f"<main>{'<p>word</p>' * 9}" + f"<{tag}>{item}x" * 70, "https://a.test/")
        lines = page.markdown.split("\n")
        assert sum(line.endswith("x") for line in lines) == 70 and max(map(len, lines)) < 60


def test_a_wide_row_does_not_fill_up_all_others():
    """A table of 2,000 cells in one row and 2,000 rows of one cell would have 4 million."""
    html = "<main><table><tr>" + "<td>a" * 300 + "<tr><td>b" * 300 + "</table>"
    rows = parse_html(html, "https://a.test/").markdown.split("\n")
    assert rows[0].count("a") == 300 and rows[1].count("---") == 300 and rows[2] == "| b |" and len(rows) == 302
