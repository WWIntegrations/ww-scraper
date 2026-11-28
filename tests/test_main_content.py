"""Main content without the page furniture: blocks named or marked as menus, sidebars,
cookie banners, comments, related posts or breadcrumbs are left out of the Markdown, and so
are bare lists of links on pages with no <main> or <article>. Offline."""
import time

from ww_scraper.extract import parse_html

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
    t0 = time.monotonic()
    out = md(f"<main>{ARTICLE}{deep}</main>")
    assert keeps_article(out) and time.monotonic() - t0 < 5
