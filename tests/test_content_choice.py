"""What of a page is its content, on the kinds of pages the web is made of: site builders, forums, shops, lists of
articles, pages made for two kinds of screens, pages that need their scripts. Each test is a page that lost its text or
kept something else before the rules were weighed on real pages (bench/content). Offline."""
import itertools
import time

import pytest

from ww_scraper.extract import parse_html, to_markdown
from ww_scraper.tree import build_tree

WORDS = ("harbour lantern granite quarry copper falcon willow canyon river barley saddle marble thunder orchard "
         "velvet compass meadow anchor timber glacier").split()


def prose(topic: str, sentences: int = 8) -> str:
    """Sentences no two of which are the same on a page; each names its topic."""
    return " ".join(f"The {topic} number {i} went past the {WORDS[i % 19]} and the {WORDS[(i * 7 + 3) % 19]} of the old town."
                    for i in range(sentences))


def paragraphs(topic: str, n: int = 4, sentences: int = 6) -> str:
    return "".join(f"<p>{prose(f'{topic} {WORDS[i]}', sentences)}</p>" for i in range(n))


def md(body: str, url: str = "https://e.org/a", head: str = "") -> str:
    return parse_html(f"<!doctype html><html><head>{head}</head><body>{body}</body></html>", url).markdown


ARTICLE = '<meta property="og:type" content="article">'


# --- a block that holds the page is no furniture -------------------------------------------

@pytest.mark.parametrize("name", ["sticky-footer", "page1-footer", "cookie-wall", "sidebar", "nav-page", "popup"])
def test_a_wrapper_named_like_furniture_keeps_the_page(name):
    out = md(f'<div class="{name}"><h1>Falcons</h1>{paragraphs("falcon")}</div>')
    assert "falcon harbour number 0" in out and "falcon granite number 5" in out


@pytest.mark.parametrize("block", ['<footer>{}</footer>', '<div role="dialog">{}</div>', '<div class="cookie-notice">{}</div>',
                                   '<div class="modal"><div>{}</div></div>', '<nav>{}</nav>'])
def test_a_long_notice_is_not_the_page(block):
    out = md(f'<div class="page"><h1>Falcons</h1>{paragraphs("falcon", 2)}</div>' + block.format(paragraphs("notice", 9)))
    assert "falcon harbour number 0" in out and "notice" not in out


@pytest.mark.parametrize("block", ['<footer>{}</footer>', '<div class="modal">{}</div>', '<aside>{}</aside>'])
def test_the_only_text_of_a_page_is_its_content(block):
    assert "falcon harbour number 0" in md(block.format(paragraphs("falcon")))


def test_an_aside_that_is_never_closed_does_not_take_the_page_with_it():
    out = md(f'<aside class="toolbox"><p>Tools</p><div id="content"><h1>Falcons</h1>{paragraphs("falcon")}</div>')
    assert out.startswith("Tools") and "falcon granite number 5" in out


def test_a_site_builder_calls_everything_a_widget():
    def widget(inner, more=""):
        return f'<div class="elementor-widget {more}"><div class="elementor-widget-container">{inner}</div></div>'
    menu = "<ul>" + "".join(f'<li><a href="/{w}">{w.title()}</a></li>' for w in WORDS[:8]) + "</ul>"
    out = md(widget(menu, "elementor-widget-nav-menu") + widget("<h1>Falcons</h1>") + widget(paragraphs("falcon"))
             + '<footer class="elementor-location-footer">' + widget("<p>All rights reserved</p>") + "</footer>")
    assert out.startswith("# Falcons") and "falcon granite number 5" in out and "rights reserved" not in out


def test_a_widget_beside_an_article_is_one():
    out = md(f'<div class="post"><h1>Falcons</h1>{paragraphs("falcon")}</div>'
             '<div class="widget"><h3>Archive</h3><p>March, April and May</p></div>')
    assert "falcon granite number 5" in out and "Archive" not in out


# --- which element is it ---------------------------------------------------------------------

def test_main_with_next_to_nothing_in_it_is_not_the_content():
    out = md(f'<main><p>Loading the application</p></main><div class="text"><h1>Falcons</h1>{paragraphs("falcon")}</div>')
    assert "falcon harbour number 0" in out


def test_the_article_with_the_title_of_the_page_among_teasers():
    teasers = "".join(f'<article><h2><a href="/{w}">{w.title()}</a></h2><p>{prose(w, 3)}</p></article>' for w in WORDS[:12])
    out = md(f'<div><article><h1>Falcons</h1>{paragraphs("falcon", 3)}</article>{teasers}</div>')
    assert out.startswith("# Falcons") and "falcon granite" in out and "harbour number" not in out.replace("falcon harbour", "")


def test_a_list_of_articles_is_the_page():
    items = "".join(f"<article><h2>{w.title()}</h2><p>{prose(w, 3)}</p></article>" for w in WORDS[:9])
    out = md(f'<div class="top"><p>Menu</p></div><div class="list"><h1>News</h1>{items}</div>')
    assert all(f"{w} number 2" in out for w in WORDS[:9]) and out.startswith("# News") and "Menu" not in out


def test_two_small_articles_do_not_stand_for_a_page():
    small = "".join(f"<article><h3>{w}</h3><p>{prose(w, 1)}</p></article>" for w in WORDS[:2])
    out = md(f'<div><h1>Falcons</h1>{paragraphs("falcon")}</div><div>{small}</div>')
    assert "falcon harbour number 0" in out


@pytest.mark.parametrize("wrapper", ["<div>{}</div>", '<div role="main">{}</div>', "<main>{}</main>"])
def test_the_text_of_a_page_that_needs_its_scripts(wrapper):
    page = f'<div id="app"></div><noscript>{wrapper.format("<h1>Falcons</h1>" + paragraphs("falcon"))}</noscript>'
    out = md(page)
    assert out.startswith("# Falcons") and "falcon granite number 5" in out


def test_a_noscript_beside_a_page_says_nothing():
    out = md(f'<h1>Falcons</h1>{paragraphs("falcon")}<noscript>{paragraphs("script", 9)}</noscript>')
    assert "falcon harbour number 0" in out and "script" not in out


# --- conversations ---------------------------------------------------------------------------

THREAD = "".join(f'<div class="comment"><p>{prose(f"answer {w}", 4)}</p></div>' for w in WORDS[:6])


@pytest.mark.parametrize("url", ["https://e.org/forum/harbour", "https://forum.e.org/t/harbour/12",
                                 "https://e.org/showthread.php?t=12", "https://e.org/threads/harbour.12/"])
def test_in_a_forum_the_comments_are_the_page(url):
    out = md(f'<h1>Harbour</h1><p>{prose("question", 9)} {prose("problem", 12)}</p><div class="comments">{THREAD}</div>', url)
    assert "question number 0" in out and "answer copper number 3" in out


def test_a_page_says_itself_that_it_is_a_conversation():
    said = '<script type="application/ld+json">{"@type": "%s"}</script>'
    page = f'<h1>Harbour</h1><p>{prose("question", 9)} {prose("problem", 12)}</p><div class="comments">{THREAD}</div>'
    assert "answer copper" in md(page, head=said % "DiscussionForumPosting")
    assert "answer copper" not in md(page, head=said % "NewsArticle")
    assert "answer copper" not in md(page)
    assert "answer copper" not in md(page, "https://e.org/questions/forum/12", said % "QAPage")   # comments under answers


def test_comments_longer_than_the_article_are_left_out_of_it():
    out = md(f'<article><h1>Harbour</h1>{paragraphs("falcon", 4)}</article><div id="comments">{THREAD}{THREAD}</div>')
    assert "falcon granite number 5" in out and "answer" not in out


def test_comments_are_kept_where_a_page_says_next_to_nothing_else():
    assert "answer copper number 3" in md(f'<h1>Harbour</h1><p>What do you think?</p><div id="comments">{THREAD}</div>')


def test_the_address_of_the_page_says_forum_not_its_base():
    page = f'<h1>Harbour</h1><p>{prose("question", 9)} {prose("problem", 12)}</p><div class="comments">{THREAD}</div>'
    assert "answer copper" in md(page, "https://e.org/forum/12", '<base href="https://cdn.e.org/static/">')
    assert "answer copper" not in md(page, "https://e.org/post/12", '<base href="https://e.org/forum/">')


@pytest.mark.parametrize("panel", ["message-user", "postprofile", "user-info", "poster"])
def test_who_wrote_a_message_is_no_part_of_it(panel):
    posts = "".join(f'<div class="post"><div class="{panel}"><b>Jo{i}</b> Joined 2011, messages 4,211</div>'
                    f'<div class="body"><p>{prose(w, 4)}</p></div></div>' for i, w in enumerate(WORDS[:5]))
    out = md(f"<h1>Harbour</h1>{posts}", "https://e.org/forum/12")
    assert "copper number 3" in out and "4,211" not in out


# --- what stands around the text --------------------------------------------------------------

def test_what_stands_behind_an_article_is_something_else():
    more = "".join(f'<div class="card"><h3>{w.title()}</h3><p>{prose(w, 1)}</p></div>' for w in WORDS[4:9])
    out = md(f'<main><div class="body"><h1>Birds</h1>{paragraphs("owl", 4)}</div><section class="next">{more}</section></main>')
    assert "owl quarry number 5" in out and "Copper" not in out and "Barley" not in out


def test_the_paragraph_after_a_long_one_stays():
    out = md(f'<article><p>{prose("falcon", 40)}</p><p>The last word belongs to the harbour master.</p></article>', head=ARTICLE)
    assert "The last word" in out


def test_the_next_chapter_of_a_manual_stays():
    long, short = paragraphs("falcon", 12), paragraphs("lantern", 1)
    chapters = "".join(f'<section class="chapter"><h2>{n}</h2>{text}</section>' for n, text in (("One", long), ("Two", short)))
    assert "lantern harbour number 5" in md(f"<main>{chapters}</main>")


def test_teasers_before_an_article_go_and_its_introduction_stays():
    cards = "".join(f'<li><a href="/{w}"><h3>{w.title()} is a title of another page</h3></a></li>' for w in WORDS[4:9])
    page = (f'<main><ul class="top">{cards}</ul><div class="intro"><p>{prose("introduction", 1)}</p></div>'
            f'<div class="body"><h1>Falcons</h1>{paragraphs("falcon", 6)}</div></main>')
    out = md(page, head=ARTICLE)
    assert "title of another page" not in out and "introduction number 0" in out and "falcon harbour number 0" in out


def test_customer_reviews_are_left_out_and_the_whole_page_has_them():
    page = (f'<nav><a href="/">Home</a></nav><main><h1>Lantern</h1>{paragraphs("lantern", 3)}<section id="reviews">'
            f'<h2>Reviews</h2><p>{prose("customer", 4)}</p></section></main><footer>Imprint</footer>')
    assert "customer number" not in md(page) and "lantern harbour number 0" in md(page)
    whole = parse_html(f"<body>{page}</body>", "https://e.org/", whole=True)
    assert whole.markdown.startswith("[Home](https://e.org/)") and whole.markdown.endswith("Imprint")
    assert "customer number 3" in whole.markdown and whole.word_count > 100
    assert whole.markdown == to_markdown(build_tree(f"<body>{page}</body>"), "https://e.org/", whole=True)


def test_the_whole_page_still_keeps_hidden_text_apart():
    page = f'<main><h1>Lantern</h1>{paragraphs("lantern", 2)}</main><footer>Imprint<p hidden>SECRET</p></footer>'
    p = parse_html(f"<body>{page}</body>", "https://e.org/", hidden=True, whole=True)
    assert "Imprint" in p.markdown and "SECRET" not in p.markdown and p.hidden_text == "SECRET"
    assert parse_html(f"<body>{page}</body>", "https://e.org/", hidden=True).hidden_text == ""


@pytest.mark.parametrize("around", [
    "<aside>{}</aside>", "<footer>{}</footer>", "<nav>{}</nav>", "<main>{}</main>", "<noscript>{}</noscript>",
    "<noscript><main>{}</main></noscript>", '<div class="modal">{}</div>'])
def test_hidden_text_is_kept_apart_wherever_the_page_stands(around):
    page = around.format(f'{paragraphs("falcon", 4)}<p style="display:none">SECRET</p>')
    p = parse_html(f"<body>{page}</body>", "https://e.org/", hidden=True)
    assert "falcon granite number 5" in p.markdown and "SECRET" not in p.markdown and p.hidden_text == "SECRET"
    beside = f'<main><h1>Owls</h1>{paragraphs("owl", 6)}</main>' + ("" if around.startswith("<main") else page)
    if "<main" not in around:
        assert parse_html(f"<body>{beside}</body>", "https://e.org/", hidden=True).hidden_text == ""


def test_a_byline_stays_and_a_box_about_the_author_goes():
    page = (f'<article><h1>Falcons</h1><p class="author">By Jo Harbour, 3 May</p>{paragraphs("falcon", 3)}'
            f'<div class="author-box"><h3>Jo Harbour</h3><p>{prose("biography", 4)}</p></div></article>')
    out = md(page)
    assert "By Jo Harbour, 3 May" in out and "biography" not in out


@pytest.mark.parametrize("name", ["sr-only", "visually-hidden", "screen-reader-text", "noprint", "d-print-none"])
def test_words_for_screen_readers_only_are_not_shown(name):
    out = md(f'<main><h1>Falcons</h1>{paragraphs("falcon", 2)}'
             f'<p><a href="/x">Read<span class="{name}"> about falcons</span></a></p></main>')
    assert "[Read](https://e.org/x)" in out


def test_a_market_share_is_no_share_bar():
    page = (f'<main><h1>Falcons</h1>{paragraphs("falcon", 2)}<div class="market-share"><p>The market is large.</p></div>'
            '<div class="share"><a href="https://e.org/post">Post</a> this page</div></main>')
    out = md(page)
    assert "The market is large." in out and "this page" not in out


def test_a_page_named_share_is_kept():
    assert "falcon granite number 5" in md(f'<div class="share"><h1>Falcons</h1>{paragraphs("falcon")}<a href="/x">x</a></div>')


# --- twice the same --------------------------------------------------------------------------

def test_a_page_for_two_kinds_of_screens_is_written_once():
    block = f"<h2>Falcons</h2>{paragraphs('falcon', 2)}"
    out = md(f'<main><h1>Birds</h1><div class="desktop">{block}</div><div class="mobile"><div>{block}</div></div>'
             f'<p>{prose("owl", 3)}</p></main>')
    assert out.count("falcon harbour number 0") == 1 == out.count("## Falcons") and "owl number 2" in out


def test_the_same_ingredients_stand_under_two_products():
    list_ = f"<p>{prose('ingredient', 5)}</p>"
    out = md(f"<main><h1>Set</h1><h3>Balm</h3>{list_}<h3>Wash</h3>{list_}<h3>Balm</h3>{list_}</main>")
    assert out.count("ingredient number 4") == 2            # the third stands under the name of the first: a copy
    assert out.index("### Wash") < out.rindex("ingredient number 4")


@pytest.mark.parametrize("block", ["<table><tr><td>{0}</td><td>{0}</td></tr></table>", "<pre>{0}\n{0}</pre>",
                                   "<blockquote><p>{0}</p><p>{0}</p></blockquote>"])
def test_nothing_is_a_repetition_in_a_table_code_or_quote(block):
    text = prose("falcon", 6)
    assert md(f"<main><h1>Birds</h1><p>{prose('owl', 3)}</p>{block.format(text)}</main>").count("falcon number 5") == 2


def test_two_lists_can_have_a_step_in_common():
    step = f"<li><p>{prose('falcon', 4)}</p><p>{prose('owl', 4)}</p></li>"
    out = md(f"<main><h1>Birds</h1><h2>North</h2><ol>{step}<li>Go north.</li></ol>"
             f"<h2>South</h2><ol>{step}<li>Go south.</li></ol></main>")
    assert out.count("1. The falcon number 0") == 2 == out.count("The owl number 3") and "2. Go south." in out


def test_short_texts_are_repeated_on_purpose():
    out = md("<main><h1>Plans</h1>" + "".join(
        f"<div><h2>{w}</h2><p>Includes all updates.</p><p>Cancel at any time.</p></div>" for w in WORDS[:4]) + "</main>")
    assert out.count("Cancel at any time.") == 4


# --- lists and tables ---------------------------------------------------------------------------

def test_an_item_that_is_no_content_is_not_written_and_still_counts():
    out = md(f'<main><h1>Birds</h1><p>{prose("falcon")}</p><ol><li>Falcon</li><li class="feed-item-ad">Buy seeds</li>'
             '<li class="breadcrumb">Home</li><li>Owl</li></ol></main>')
    assert out.endswith("1. Falcon\n4. Owl")


ROWS = "".join(f'<tr class="{name}"><td>Plan {i}</td><td class="{name}">{i} zł</td></tr>'
               for i, name in enumerate(("most-popular", "card-footer", "promo", "recommended")))


@pytest.mark.parametrize("head", ['<tr><th>Plan</th><th class="th__promo">Promo</th></tr>',
                                  "<tr><td>Plan</td><td>Promo</td></tr>"])
def test_the_name_of_a_row_or_a_column_says_nothing_about_the_page(head):
    out = md(f"<main><h1>Birds</h1><p>{prose('falcon')}</p><table>{head}{ROWS}</table></main>")
    assert out.endswith("| Plan | Promo |\n| --- | --- |\n" + "\n".join(f"| Plan {i} | {i} zł |" for i in range(4)))


def test_a_table_as_the_frame_of_a_page():
    out = md(f'<table><tr><td class="sidebar">Latest news <a href="/x">Owls</a></td><td><h1>Birds</h1>{paragraphs("falcon")}</td>'
             '</tr></table>')
    assert "falcon granite number 5" in out and "Latest news" not in out


def test_what_stands_behind_a_long_item_or_row_is_the_next_one():
    long = f"<div>{paragraphs('falcon')}</div>"
    out = md(f"<main><h1>Birds</h1><ol><li>{long}</li><li class=x>Owl</li></ol></main>", head=ARTICLE)
    assert out.endswith("2. Owl")
    rows = f"<tr><th>Text</th><td>{long}</td></tr><tr class=x><th>Size</th><td>40 cm</td></tr>"
    out = md(f"<main><h1>Birds</h1><table>{rows}</table></main>", head=ARTICLE)
    assert out.endswith("| Size | 40 cm |")


def test_what_plugins_write_under_a_post_and_a_forum_under_a_quote():
    like = ('<div class="sharedaddy sd-block sd-like jetpack-likes-widget-wrapper"><h3 class="sd-title">Like this:</h3>'
            '<div class="likes-widget-placeholder"><span>Like</span> <span class="loading">Loading...</span></div></div>'
            '<div class="jp-relatedposts"><h3 class="jp-relatedposts-headline"><em>Related</em></h3></div>')
    assert md(f"<main><h1>Birds</h1><p>{prose('falcon')}</p>{like}</main>").endswith("of the old town.")
    quote = ('<blockquote class="bbCodeBlock"><div class="bbCodeBlock-expandContent">I saw an owl.</div>'
             '<div class="bbCodeBlock-expandLink"><a role="button">Click to expand...</a></div></blockquote>')
    text = md(f"<main><h1>Birds</h1>{quote}<p>{prose('falcon')}</p></main>")
    assert text.startswith("# Birds\n\n> I saw an owl.\n\nThe falcon")


# --- no page takes long ----------------------------------------------------------------------

@pytest.mark.parametrize("make", [
    lambda k: "<div class='widget share'>" * k + "<a href='https://x.com/intent'>a</a>" * k,
    lambda k: "".join(f"<article><h2>{i}</h2><p>{prose('x', 1)}</p></article>" for i in range(k)),
    lambda k: ("<article>" * 100 + "text " * 20 + "</article>" * 100) * (k // 100),
    lambda k: ("<main>" * 100 + "<i></i>" * 50 + "</main>" * 100) * (k // 100),
    lambda k: ("<div>" * 100 + "<p>" + "word " * 100 + "</p>" + "</div>" * 100) * (k // 100),
    lambda k: "<div>" * 100 + "".join(f"<a href='#s{i}'>title {i}</a>" for i in range(k)) + "</div>" * 100
    + "".join(f"<h2 id=s{i}>title {i}</h2>" for i in range(k // 10)),
    lambda k: "<ul>" + ("<li><div>" + "<i></i>" * 30 + "<a href='/x'>the title of a page</a></div></li>") * (k // 10) + "</ul>",
    lambda k: ("<p>Contents</p><p>" + "".join(f"<a href='#{w}'>{w}</a>" for w in WORDS[:4]) + "</p>") * (k // 2)
    + "".join(f"<h2 id={w}>{w}</h2>" for w in WORDS[:4]),
    lambda k: "<table>" + "<tr class=promo><td class=promo>x<td class=promo>y" * k + "</table>",
], ids=["widgets", "articles", "nested articles", "empty mains", "repeats", "contents", "teasers", "many contents", "rows"])
def test_the_choice_stays_linear(make):
    def secs(k):
        page = make(k)
        best = 9.0
        for _ in itertools.repeat(None, 3):
            t = time.process_time()
            md(page, head=ARTICLE)
            best = min(best, time.process_time() - t)
        return best
    small, large = secs(2000), secs(8000)
    assert large < 12 * small + 0.25, (small, large)


@pytest.mark.parametrize("label", [
    "<div class=box>Advertisement</div>", "<p><span>ADVERTISEMENT</span></p>", "<div><div><strong> Werbung </strong></div></div>",
    "<section><p>Sponsored</p></section>", "<div>\u5e83\u544a</div>"])
def test_the_word_that_stood_over_an_ad_goes(label):
    said = label.replace("<", " <").replace(">", "> ").split()
    out = md(f'<main><h1>Falcons</h1>{paragraphs("falcon", 2)}{label}{paragraphs("owl", 2)}</main>')
    assert not [w for w in said if w[0] not in "<" and ">" not in w and w in out] and "owl harbour number 0" in out


@pytest.mark.parametrize("html", [
    "<p><strong>Ads</strong>: they cost the most.</p>", "<h2>Ads</h2>", "<ul><li>Ads</li><li>Mails</li></ul>",
    "<table><tr><th>Ads</th><th>Mails</th></tr><tr><td>1</td><td>2</td></tr></table>", "<p><a href=/ads>Ads</a></p>",
    "<p><code>Ads</code></p>", "<p>We sell <em>Ads</em></p>", "<ul><li><p>Ads</p></li></ul>", "<h3><span>Ads</span></h3>"])
def test_the_same_word_in_the_text_stays(html):
    assert "Ads" in md(f'<main><h1>Falcons</h1>{paragraphs("falcon", 2)}{html}{paragraphs("owl", 2)}</main>')


def test_a_post_that_an_article_shows_is_no_share_bar():
    post = ('<div class="{}"><blockquote class="twitter-tweet"><p>The falcon came back to the tower this morning.</p>'
            '- Jo Harbour <a href="https://social.example/jo/1">May 3</a></blockquote></div>')
    page = '<main><h1>Falcons</h1>{}{}{}</main>'
    for name in ("social-embed", "widget", "embed social"):
        assert "came back to the tower" in md(page.format(paragraphs("falcon", 2), post.format(name), paragraphs("owl", 2)))
    box = '<div class="social"><blockquote><a href="https://social.example/owls">Owls of the old town</a></blockquote></div>'
    assert "Owls of the old town" not in md(page.format(paragraphs("falcon", 2), box, paragraphs("owl", 2)))


@pytest.mark.parametrize("url, talk", [
    ("https://e.org/2019/12/03/our-open-thread-about-giving/", False),
    ("https://e.org/news/the-board-discusses-forum-rules", False),
    ("https://e.org/a-forum-for-owls.html", False), ("https://e.org/forum/owls", True), ("https://e.org/threads/owls.12/", True),
    ("https://e.org/viewtopic.php?t=12", True), ("https://forums.e.org/t/owls", True), ("https://e.org/discuss-owls/12", True)])
def test_a_word_of_the_title_in_the_address_makes_no_forum(url, talk):
    page = (f'<main><h1>Owls</h1>{paragraphs("owl", 4)}<div class="comments">'
            + "".join(f'<div class="comment"><p>{prose(f"answer {w}", 3)}</p></div>' for w in WORDS[:4]) + "</div></main>")
    assert ("answer quarry number 0" in md(page, url)) is talk
