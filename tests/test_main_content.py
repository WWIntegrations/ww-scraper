"""Main content without the page furniture: blocks named or marked as menus, sidebars,
cookie banners, comments, related posts or breadcrumbs are left out of the Markdown, and so
are bare lists of links on pages with no <main> or <article>, the signs that only mark a place,
and a table of contents that says the headings of the page again. Offline."""
import time

import pytest

from ww_scraper.extract import heading, parse_html

ARTICLE = ("<h1>Harbour lantern</h1><p>" + "The river runs past the granite quarry. " * 12 + "</p>"
           "<p>" + "Copper falcons nest in the willow canyon. " * 10 + "</p>")


def md(body: str) -> str:
    return parse_html(f"<html><body>{body}</body></html>", "https://e.org/a").markdown


def keeps_article(out: str) -> bool:
    return out.startswith("# Harbour lantern") and "granite quarry" in out and "willow canyon" in out


def test_div_layout_without_semantic_tags():
    out = md('<div id="header"><ul class="menu"><li><a href="/shop">Shop</a></li>'
             '<li><a href="/blog">Blog</a></li></ul></div>'
             f'<div id="wrapper"><div id="content">{ARTICLE}</div>'
             '<div id="sidebar"><div class="widget"><h3>Archives</h3><p>March April</p></div></div></div>'
             '<div id="footer"><p>Copyright rights reserved</p></div>')
    assert keeps_article(out)
    for gone in ("Shop", "Blog", "Archives", "March", "Copyright"):
        assert gone not in out


def test_cookie_banner_and_newsletter_box():
    out = md(f'<div class="page">{ARTICLE}</div>'
             '<div id="cookie-consent"><p>We use cookies.</p><span>Accept</span></div>'
             '<div class="newsletter-signup"><h2>Newsletter</h2><p>Get our deals.</p></div>')
    assert keeps_article(out)
    for gone in ("cookies", "Accept", "Newsletter", "deals"):
        assert gone not in out


def test_sidebar_comments_related_and_breadcrumbs_inside_main():
    out = md('<main><ol class="breadcrumb"><li><a href="/">Home</a></li><li>Blog</li></ol>'
             f'<article>{ARTICLE}<div class="related-posts"><h3>Related stories</h3><p>Other post.</p></div>'
             '</article>'
             '<div id="comments" class="comments-area"><h2>3 Comments</h2><p>Nice one!</p>'
             '<div id="respond"><h3>Leave a reply</h3></div></div>'
             '<div class="sidebar"><p>Popular tags</p></div></main>')
    assert "Harbour lantern" in out and "granite quarry" in out
    for gone in ("Home", "Related stories", "Other post", "Comments", "Nice one", "Leave a reply",
                 "Popular tags"):
        assert gone not in out


def test_aria_landmark_roles():
    out = md('<div role="banner"><div role="navigation"><a href="/x">Products</a></div></div>'
             f'<div class="col-main">{ARTICLE}</div>'
             '<div role="complementary"><p>Sponsored offer</p></div>'
             '<div role="contentinfo"><p>Imprint and terms</p></div>')
    assert keeps_article(out)
    for gone in ("Products", "Sponsored", "Imprint"):
        assert gone not in out


def test_bare_link_lists_are_dropped_when_the_page_has_no_main_or_article():
    links = "".join(f'<li><a href="/c{i}">Category {i}</a></li>' for i in range(6))
    out = md(f'<div class="top"><ul>{links}</ul></div><div class="col-8">{ARTICLE}</div>')
    assert keeps_article(out) and "Category" not in out


# --- what must stay ---------------------------------------------------------------------

def test_a_wrapper_named_after_its_sidebar_keeps_the_article():
    # Genesis and similar themes wrap content and sidebar in one element
    out = md(f'<div class="content-sidebar-wrap"><div class="content">{ARTICLE}</div>'
             '<div class="sidebar"><p>Popular tags</p></div></div>')
    assert keeps_article(out) and "Popular tags" not in out
    out = md(f'<div class="with-sidebar"><div>{ARTICLE}</div><div class="sidebar"><p>Tags</p></div></div>')
    assert keeps_article(out)                    # holds most of the text: not furniture


def test_a_named_block_that_holds_the_title_stays():
    out = md(f'<div class="post-header"><h1>Harbour lantern</h1></div><div class="nav-layout">{ARTICLE}</div>')
    assert keeps_article(out)


def test_a_restaurant_menu_is_content_not_navigation():
    dishes = "".join(f"<li>Soup {i} with fennel - 12 zl</li>" for i in range(6))
    out = md(f'<main><h1>Our menu</h1><div class="menu"><ul>{dishes}</ul></div></main>')
    assert "Soup 5 with fennel" in out


def test_link_lists_inside_main_stay():
    links = "".join(f'<li><a href="/s{i}">Source {i}</a></li>' for i in range(6))
    out = md(f"<main>{ARTICLE}<h2>See also</h2><ul>{links}</ul></main>")
    assert "[Source 5](https://e.org/s5)" in out


def test_tags_under_a_quote_stay():
    quote = ('<div class="quote"><span class="text">The world as we have created it.</span>'
             '<div class="tags">Tags: <a href="/t/change">change</a> <a href="/t/deep">deep</a> '
             '<a href="/t/thinking">thinking</a> <a href="/t/world">world</a></div></div>')
    out = md(f'<div class="container"><h1>Quotes</h1>{quote * 3}</div>')
    assert out.count("[thinking]") == 3


def test_named_blocks_stay_linear_on_deep_nesting():
    deep = '<div class="sidebar">' * 2000 + "<p>end</p>" + "</div>" * 2000
    t0 = time.process_time()
    out = md(f"<main>{ARTICLE}{deep}</main>")
    assert keeps_article(out) and time.process_time() - t0 < 5


# --- places on the page --------------------------------------------------------------------

@pytest.mark.parametrize("html, text", [
    ('<h2>Install<a class="headerlink" href="#install" title="Link to this heading">\u00b6</a></h2>', "## Install"),       # Sphinx
    ('<h2 id="install">Install<a href="#install" class="hash-link">\u200b</a></h2>', "## Install"),                       # Docusaurus
    ('<h2 id="install"><a class="header-anchor" href="#install">#</a> Install</h2>', "## Install"),                       # VuePress
    ('<h2 id="install"><a href="#install">Install</a></h2>', "## Install"),                                              # MDN
    ('<a href="#install"><h2 id="install">Install</h2></a>', "## Install"),
    ('<p id="p-1">Clients MUST wait.<a href="#p-1" class="pilcrow">\u00b6</a></p>', "Clients MUST wait."),                # an RFC
    ('<p>A note.\u00a0<a class="footnote-backref" href="#fnref:1">&#8617;</a></p>', "A note."),                           # Markdown notes
    ('<p>A note. <a href="#ref-1">\u21a9\ufe0e</a> <a href="#ref-2">\u21a9\ufe0e</a></p>', "A note."),
])
def test_signs_that_mark_a_place_are_no_text(html, text):
    page = parse_html(f"<main><h1>Guide</h1>{html}<p>End.</p></main>", "https://e.org/a")
    assert page.markdown == f"# Guide\n\n{text}\n\nEnd."
    assert page.headings["h2"] == (["Install"] if "Install" in text else [])


@pytest.mark.parametrize("html, text", [
    ('<p>From 12 zl<a href="#terms">*</a></p>', "From 12 zl[*](https://e.org/a#terms)"),
    ('<p>Dose 5 mg<a href="#n">\u2020</a></p>', "Dose 5 mg[\u2020](https://e.org/a#n)"),
    ('<p>As Koster wrote<sup><a href="#cite_note-1">[1]</a></sup></p>', "As Koster wrote[[1]](#cite_note-1)"),
    ('<p>As Koster wrote<a href="#fn1"><sup>1</sup></a></p>', "As Koster wrote[1](#fn1)"),
    ('<p>As Koster wrote<a role="doc-noteref" href="#fn1">1</a></p>', "As Koster wrote[1](#fn1)"),
    ('<p>See <a href="#limits">the limits</a>.</p>', "See [the limits](https://e.org/a#limits)."),
    ('<h3><a href="/lamp">Lamp</a></h3>', "### [Lamp](https://e.org/lamp)"),
    ('<p><a href="#">Show all</a></p>', "Show all"),
    ("<p>Write <em>*</em> or <b>**</b> for <em>all</em>.</p>", "Write * or ** for *all*."),
])
def test_marks_of_notes_and_other_links_stay(html, text):
    assert parse_html(f"<main><p>Start.</p>{html}<p>End.</p></main>", "https://e.org/a").markdown == f"Start.\n\n{text}\n\nEnd."


@pytest.mark.parametrize("html, text", [
    ("10<sup>6</sup> cells, 5 m<sup>2</sup>, 9 s<sup>\u22121</sup>", "10\u2076 cells, 5 m\u00b2, 9 s\u207b\u00b9"),
    ("19<sup>99</sup> zł, 19<sup>,99</sup> zł", "19\u2079\u2079 zł, 19,99 zł"),
    ("<b>10</b><sup>6</sup>, 2<span><sup>10</sup></span>", "**10**\u2076, 2\u00b9\u2070"),
    ("battery life<sup>1</sup> and range<sup>1, 2</sup>", "battery life\u00b9 and range\u00b9,\u00b2"),
    ("Ann Smith<sup>a,b</sup> and Jan", "Ann Smith\u1d43,\u1d47 and Jan"),
    ("Lamp<sup>TM</sup>, Lamp<sup>\u00ae</sup>", "Lamp\u2122, Lamp\u00ae"),
    ("the 20<sup>th</sup> century, no<sup>o</sup> 5, 1<sup>er</sup>", "the 20th century, noo 5, 1er"),
    ("H<sub>2</sub>O, 1010<sub>2</sub>, x<sub>n+1</sub>", "H2O, 1010\u2082, xn+1"),
    ("<sup>1</sup> Tested in a lab.", "1 Tested in a lab."),
    ("see <sup>1</sup> and <a href='/a'><sup>2</sup></a>", "see 1 and [2](https://e.org/a)"),
])
def test_what_stands_above_the_line_makes_no_other_number(html, text):
    """10<sup>6</sup> is not 106."""
    assert parse_html(f"<main><p>Start.</p><p>{html}</p><p>End.</p></main>", "https://e.org/a").markdown == f"Start.\n\n{text}\n\nEnd."


def test_an_image_without_words_only_decorates():
    page = parse_html('<main><p>Lamp <img src="/dot.svg" alt=""><img src="/lamp.jpg" alt="A brass lamp"><img src="/x.jpg"></p></main>',
                      "https://e.org/a")
    assert page.markdown == "Lamp ![A brass lamp](https://e.org/lamp.jpg)![](https://e.org/x.jpg)"
    assert len(page.images) == 3


SECTIONS = ("Overview", "Before you start", "Install the lamp", "Care and cleaning", "Warranty")


def sections(numbers=True, level=2) -> str:
    return "".join(f'<h{level} id="s{i}">{f"{i + 1}. " if numbers else ""}{name}</h{level}><p>{name} takes some words to explain.</p>'
                   for i, name in enumerate(SECTIONS))


@pytest.mark.parametrize("contents", [
    "<ul>{}</ul>", "<ol>{}</ol>", '<div class="box">{}</div>', '<div class="box"><p>{}</p></div>',
    '<ul><li><a href="#top">Guide</a><ul>{}</ul></li></ul>',
])
@pytest.mark.parametrize("numbers", [True, False])
def test_a_table_of_contents_says_the_headings_again(contents, numbers):
    item = '<li><a href="#s{}">{}</a></li>' if "l>{}" in contents else '<a href="#s{}">{}</a> | '
    listed = contents.format("".join(item.format(i, name) for i, name in enumerate(SECTIONS)))
    out = md(f'<main><h1 id="top">Guide</h1>{listed}{sections(numbers)}</main>')
    assert out.startswith("# Guide\n\n## " + ("1. " if numbers else "") + "Overview\n\nOverview takes")
    assert all(out.count(name) == 2 for name in SECTIONS)


LISTED = "<ul>" + "".join(f'<li><a href="#s{i}">{name}</a></li>' for i, name in enumerate(SECTIONS)) + "</ul>"


@pytest.mark.parametrize("contents, stays", [
    (f"<p>In this article</p>{LISTED}", ""),
    (f"<div class=x><div><b>Contents</b> <span>[hide]</span></div>{LISTED}</div>", ""),
    (f"<p><strong>Spis treści:</strong></p><button>Show</button><div>{LISTED}</div>", ""),
    (f"<h2>On this page</h2>{LISTED}", ""),
    (f"<h2>The lamp</h2>{LISTED}<p>It is brass.</p>", "## The lamp\n\nIt is brass.\n\n"),       # the title of the text too
    (f"<p>By Jane Smith</p><p>Contents</p>{LISTED}", "By Jane Smith\n\n"),
    (f"<p>Read this first.</p>{LISTED}", "Read this first.\n\n"),
    (f"<p>All that one ever wanted to know of lamps</p>{LISTED}", "All that one ever wanted to know of lamps\n\n"),
    (f"<p>Brass</p><div>Contents{LISTED}</div>", "Brass\n\nContents\n\n")])                      # no element holds it alone
def test_the_title_of_a_table_of_contents_goes_with_it(contents, stays):
    out = md(f"<main><h1>Guide</h1>{contents}{sections()}</main>")
    assert out.startswith(f"# Guide\n\n{stays}## 1. Overview\n\nOverview takes")


def test_links_to_places_that_say_something_stay():
    chosen = "".join(f'<a href="#s{i}">{SECTIONS[i]}</a>, ' for i in range(4))
    many = "".join(f'<h2 id="m{i}">Part {"abcdefghij"[i]}</h2><p>Some words.</p>' for i in range(10))
    # four of fifteen sections, in a cell: which ones is what the table says
    out = md(f"<main><h1>Guide</h1><table><tr><td>Lamp</td><td>{chosen}</td></tr></table>{sections()}{many}</main>")
    assert "| Lamp | [Overview](https://e.org/a#s0), [Before you start](https://e.org/a#s1)," in out
    # questions that no heading asks again
    asked = "".join(f'<li><a href="#q{i}">How long does part {i} last?</a></li>' for i in range(6))
    assert "How long does part 5 last?" in md(f"<main><h1>Questions</h1><ul>{asked}</ul>{sections()}</main>")
    # words between the links
    told = f"<p>Read first: {chosen}then the rest.</p>"
    assert "Read first: [Overview]" in md(f"<main><h1>Guide</h1>{told}{sections()}</main>")


def test_the_furniture_of_a_wiki_is_left_out():
    edit = ('<span class="mw-editsection"><span class="mw-editsection-bracket">[</span><a href="/w?action=edit&amp;section=1">edit</a>'
            '<span class="mw-editsection-bracket">]</span></span>')
    languages = "".join(f'<li><a href="https://{c}.wiki.test/Lantern">{c}</a></li>' for c in ("ar", "cs", "de", "pl"))
    out = md('<main><h1>Harbour lantern</h1>'
             f'<div class="vector-dropdown mw-portlet mw-portlet-lang"><label>28 languages</label><ul>{languages}</ul></div>'
             '<div class="mw-indicators"><a href="/wiki/Protection"><img alt="Protected" src="/lock.svg"></a></div>'
             f'<h2>History {edit}</h2><div class="mw-heading"><h2>Design</h2>{edit}</div><p>It was built in 1901.</p>'
             '<ol><li><span class="mw-cite-backlink">^ <a href="#r1">a</a> <a href="#r2">b</a></span> Port archive, 1902.</li></ol>'
             '<div class="printfooter">Retrieved from "<a href="/w?oldid=1">/w?oldid=1</a>"</div>'
             '<div class="catlinks"><a href="/wiki/Categories">Categories</a>: <a href="/wiki/Lamps">Lamps</a></div></main>')
    assert out == "# Harbour lantern\n\n## History\n\n## Design\n\nIt was built in 1901.\n\n1. Port archive, 1902."


def test_contents_stay_linear_on_deep_nesting():
    links = "".join(f'<a href="#x{i}">place {i}</a>' for i in range(3000))
    t0 = time.process_time()
    out = md(f'<main>{ARTICLE}{"<div>" * 400}{links}{"</div>" * 400}</main>')
    assert "place 2999" in out and time.process_time() - t0 < 5


@pytest.mark.parametrize("line, found", [
    ("## Install", (2, "Install")), ("- ### Free returns", (3, "Free returns")), ("  - 2. # Step two", (1, "Step two")),
    ("   ### Behind code", (3, "Behind code")), ("  1. ## In a list", (2, "In a list")),
    ("- # ", None), ("- no", None), ("a - # b", None), ("-# b", None), ("#b", None), ("1. #b", None), ("- " * 5000 + "x", None),
])
def test_a_heading_in_an_item_of_a_list(line, found):
    assert heading(line) == found
