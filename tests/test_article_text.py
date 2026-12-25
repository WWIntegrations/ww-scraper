"""The text of an article alone (article_text.py): what its writer wrote, without the headline, the byline, the date and
the captions around it, which the `articles` actor stores in fields of their own."""
import random
import re

import pytest

from raw_site import RawSite, answer
from test_runs_and_data import items, run
from ww_scraper.extract import parse_html

URL = "https://news.example/a"
ONE = "The harbour was built in 1890 by hand, and for sixty years every ship that came in was unloaded by hand as well."
TWO = "Then the cranes came. Within ten years nine of ten dockers had gone, and the town had to find another way to live."
THREE = "Today the warehouses hold flats and a museum, and the last crane is a monument that children are allowed to climb."


def text(body: str, **more) -> str:
    return parse_html(f"<html><body><main>{body}</main></body></html>", URL, article=True, **more).article


def p(*paragraphs: str) -> str:
    return "".join(f"<p>{x}</p>" for x in paragraphs)


ALL = "\n\n".join((ONE, TWO, THREE))


def test_a_news_article_without_what_stands_around_it():
    page = parse_html(f"""<html><body><main><article>
        <div class="section"><a href="/business">Business</a></div>
        <h1>How the harbour lost its cranes</h1>
        <div class="byline">By <a href="/jane">Jane Smith</a><time>3 May 2026</time></div>
        <div class="tools"><button>Save</button> <span>5 min read</span></div>
        <figure><img src="/crane.jpg" alt="A crane"><figcaption>The last crane. Photo: Jan Kowal</figcaption></figure>
        <p>{ONE}</p><h2>The end of the dockers</h2><p>{TWO}</p>
        <figure><img src="/flats.jpg" alt="Flats"><figcaption>Flats where the cotton lay</figcaption></figure>
        <p>{THREE}</p>
        <div class="tags"><a href="/t/harbour">Harbour</a> <a href="/t/work">Work</a></div>
        <h3>More on this</h3><ul><li><a href="/b">The museum opens</a></li><li><a href="/c">A town of ships</a></li></ul>
        </article></main></body></html>""", URL, article=True)
    assert page.article == (f"![A crane](https://news.example/crane.jpg)\n\n{ONE}\n\n## The end of the dockers\n\n{TWO}\n\n"
                            f"![Flats](https://news.example/flats.jpg)\n\n{THREE}")
    for around in ("# How the harbour", "Jane Smith", "The last crane.", "Flats where"):
        assert around in page.markdown and around not in page.article     # the content of the page has them as before


def test_it_comes_only_when_asked_for():
    page = parse_html(f"<main><h1>Title</h1>{p(ONE)}</main>", URL)
    assert page.article == "" and page.markdown == f"# Title\n\n{ONE}"


@pytest.mark.parametrize("above, stays", [
    ("<h1>Title</h1>", ""),
    ("<h1>Title</h1><p>By Jane Smith</p>", ""),
    ("<h1>Title</h1><p>Gdansk, 3 May 2026, 14:05</p>", ""),
    ("<h1>Title</h1><p>3 maja 2026</p>", ""),
    ("<h1>Title</h1><div>Some box</div>", ""),
    ("<h1>Title</h1><p><a href=/a>Another article of this site</a></p>", ""),
    ("<p>Jane Smith</p><h1>Title</h1>", ""),
    ("<h1>Title</h1><p>A town learns to live again.</p>", "A town learns to live again.\n\n"),
    ("<h1>Title</h1><h2>Before the cranes</h2>", "## Before the cranes\n\n"),
    ("<h1>Title</h1><ul><li>Sixty years by hand</li><li>Ten years of cranes</li></ul>",
     "- Sixty years by hand\n- Ten years of cranes\n\n"),
    # a standfirst stays, although a byline follows it: as a paragraph and as a heading
    (f"<h1>Title</h1><p>{THREE}</p><p class=byline>Jane Smith</p>", f"{THREE}\n\n"),
    (f"<h1>Title</h1><div><h2>{THREE}</h2></div><div class=byline>Jane Smith</div>", f"## {THREE}\n\n"),
    ("<h1>Title</h1><p>A town learns to live without its cranes.</p><p class=date>3 May</p>",
     "A town learns to live without its cranes.\n\n")])
def test_above_the_text(above, stays):
    assert text(above + p(ONE, TWO)) == f"{stays}{ONE}\n\n{TWO}"


@pytest.mark.parametrize("behind, stays", [
    ("<p>So it goes.</p>", "\n\nSo it goes."),
    ("<div>Share this</div>", ""),
    ("<p>So it goes.</p><div>Share this</div><p>Subscribe now</p>", "\n\nSo it goes."),
    ("<p><a href=/a>Harbour archive</a></p><p><a href=/b>Town museum</a></p>",
     "\n\n[Harbour archive](https://news.example/a)\n\n[Town museum](https://news.example/b)"),
    ("<h2>Read next</h2><div><a href=/a>The museum opens</a></div>", ""),
    ("<h2>Sources</h2><ul><li><a href=/a>Harbour archive, 1950</a></li></ul>",
     "\n\n## Sources\n\n- [Harbour archive, 1950](https://news.example/a)"),
    ("<table><tr><td>Cranes</td><td>12</td></tr></table>", "\n\n| Cranes | 12 |\n| --- | --- |")])
def test_behind_the_text(behind, stays):
    assert text("<h1>Title</h1>" + p(ONE, TWO) + behind) == f"{ONE}\n\n{TWO}{stays}"


def test_a_line_about_the_article_between_its_first_paragraphs():
    got = text(p(ONE) + "<div class=meta><span>Jane Smith</span></div><p>Updated 4 May 2026</p><h2>1950</h2>" + p(TWO, THREE)
               + "<p>Updated 5 May 2026</p>" + p(ONE[:-1] + ", they say."))
    assert got.startswith(f"{ONE}\n\n## 1950\n\n{TWO}\n\n{THREE}\n\nUpdated 5 May 2026\n\n")     # further down it is text


@pytest.mark.parametrize("line", [
    "By Jane Smith", "BY JANE SMITH AND TOM BROWN", "Von Hans Müller und Jana Klein", "Por Juan Pérez", "Fot. Jan Kowal",
    "Photo via the port", "© 2026 The Harbour Times", "3 May 2026", "May 3, 2026", "3. Mai 2026", "3 maja 2026",
    "3. května 2026", "1er mai", "22 de janeiro de 2018 às 0:13", "2026-05-03", "05/03/26", "2024年5月3日", "2024년 5월 3일",
    "Gdansk, 3 May, 14:05", "5 min read", "2 hours ago", "3 godz. temu", "Dec 17, 2025 • 5 min read • Business",
    "Last updated: Dec 4", "Opublikowano 3 maja", "By<b>Jane Smith</b><i>May 3</i>"])
def test_who_and_when(line):
    assert text(p(ONE, line, TWO, THREE)) == ALL


@pytest.mark.parametrize("line", [
    "1989", "1. Decide what to keep", "Tickets: $12.50", "Starting from $12.99", "When: 3 May 2026, 14:05", "Class of 2018",
    "Time/Location: MW 2:15-3:30, SEC LL2-224", "She said: “I was ten in 1942.”", "He was born in 1932.[1]", "Version 3.11",
    "“The ferry leaves at 10:45.”", "Von Hamburg nach Rio", "Od Gdańska do Szczecina", "5 out of 10 dockers", "Tools of 2026",
    "By hand, for sixty years", "The museum opens on 3 May 2026 with a show about cranes"])
def test_a_line_with_a_number_or_a_name_is_not_yet_about_the_article(line):
    assert text(p(ONE, line, TWO, THREE)) == "\n\n".join((ONE, line, TWO, THREE))
    code = "pip install harbour==3.11.10"
    assert text(p(ONE) + f"<pre>{code}</pre>" + p(TWO)) == f"{ONE}\n\n```\n{code}\n```\n\n{TWO}"


@pytest.mark.parametrize("line, goes", [
    ("<p class=byline>Jane Smith</p>", True),
    ("<p>Jane Smith, <time>noon</time></p>", True),
    ("<p>The bridge is up from <time>noon</time> on</p>", False),
    ("<p><span class=author>Jane Smith</span>, Leeds</p>", True),
    ("<p><span class=timestamp>00:05</span> Welcome to the show, dear listeners.</p>", False),
    ("<p>The market opens at <time>10:00</time> on Sundays.</p>", False),
    ("<div class='admonition info'><p>Only on the quay</p></div>", False),
    ("<div class='post-info'><p>Only on the quay</p></div>", True),
    ("<pre><span class=hljs-meta>$ </span>npm install harbour</pre>", False)])
def test_a_name_in_a_line_speaks_for_it_when_the_line_says_little_else(line, goes):
    whole = parse_html(line, URL).markdown
    assert whole and text(p(ONE) + line + p(TWO)) == (f"{ONE}\n\n{TWO}" if goes else f"{ONE}\n\n{whole}\n\n{TWO}")


def test_a_byline_as_long_as_a_paragraph():
    long = "Reviewed by Jane Smith, Trial Attorney at Morgan and Partners of Leeds, on December 9, 2024."
    team = "By Jane Smith, Harbour and Home Expert, and Tom Brown, Certified Master of the Cranes of the North"
    assert len(long) > 80 and len(team) > 80
    for line in (long, team):
        assert text(f"<h1>Title</h1><p class=byline>{line}</p>" + p(ONE, TWO, THREE)) == ALL
        assert text(p(ONE) + f"<p class=byline>{line}</p>" + p(TWO, THREE)) == ALL
    assert text(p(long, TWO, THREE)).startswith(long)       # only its words say so: it can be a text about an attorney


def test_a_notice_above_the_headline():
    notice = "We test all kettles ourselves. If you buy one through a link on this page, we may earn some money for that."
    rest = [x[::-1] for x in (ONE, TWO, THREE)]
    assert text(p(notice) + "<h1>Kettles</h1><p>By Jane Smith</p>" + p(ONE, TWO, THREE, *rest)) == "\n\n".join((ALL, *rest))
    # but a headline in the middle of a text is the title of a part
    got = text(p(ONE, TWO, THREE) + "<h1>Part two</h1>" + p(*rest * 4))
    assert got.startswith(f"{ALL}\n\n# Part two\n\n")


def test_first_level_headings_as_titles_of_the_parts():
    intro = "A long list of the games that I played this year."
    games = text(f"<h1>My games</h1><p>{intro}</p><h1>Tabletop</h1>{p(ONE)}<h1>Video</h1>{p(TWO, THREE)}"
                 "<h1>Books</h1><p>Only one.</p>")
    assert games == f"{intro}\n\n# Tabletop\n\n{ONE}\n\n# Video\n\n{TWO}\n\n{THREE}\n\n# Books\n\nOnly one."
    assert text(f"<h1>My site</h1><h1>My games</h1>{p(ONE, TWO)}<h1>Read next</h1><p>Another one.</p>") == f"{ONE}\n\n{TWO}"


def test_the_headline_goes_even_if_it_is_no_first_level_heading():
    page = ("<html><head><title>How the harbour lost its cranes | The Harbour Times</title></head><body><main><h2>Tuesday</h2>"
            "<h3>How the Harbour lost its Cranes</h3><h2>Before</h2>" + p(ONE, TWO) + "</main></body></html>")
    assert parse_html(page, URL, article=True).article == f"## Before\n\n{ONE}\n\n{TWO}"
    page = page.replace("<title>How the harbour lost its cranes | ", "<title>")         # then it is one heading of several
    assert parse_html(page, URL, article=True).article.startswith("## Tuesday\n\n### How the Harbour")


@pytest.mark.parametrize("title", ["Key points", "TL;DR", "Najważniejsze", "要点"])
def test_what_the_article_says_in_short(title):
    points = ["The pier stays open until the end of March.", "Ferries run twice a day, in winter as well."]
    head = f"<h1>Title</h1><h2>{title}</h2><ul><li>{points[0]}</li><li>{points[1]}</li></ul><p>By Jane Smith</p>"
    assert text(head + p(ONE, TWO, THREE)) == f"## {title}\n\n- {points[0]}\n- {points[1]}\n\n{ALL}"
    head = f"<h1>Title</h1><h2>{title}</h2><ul><li><a href=/1>{points[0]}</a></li><li><a href=/2>{points[1]}</a></li></ul>"
    assert text(head + "<p>By Jane Smith</p>" + p(ONE, TWO, THREE)) == ALL          # other articles


def test_a_sentence_with_a_link_ends_no_text():
    head = "<p>useState adds a variable.</p><pre>const [s, set] = useState(0)</pre><h2>Reference</h2>"
    for line in ("<p><a href=#usage>See more examples below.</a></p>", "<p>See <a href=/all>the full list of options</a>.</p>"):
        got = text(head + line + p(ONE, TWO))
        assert got.startswith("useState adds a variable.\n\n```\nconst") and "## Reference" in got
    assert text(head + "<p><a href=/all>Another article of this site.</a></p>" + p(ONE, TWO, THREE)) == ALL


@pytest.mark.parametrize("behind, stays", [
    ("<section><h2>See also</h2><ul><li><a href=/f>Fetch API</a></li></ul></section>",
     "\n\n## See also\n\n- [Fetch API](https://news.example/f)"),
    ("<div>Share this</div><section><h2>References</h2><p><a href=/f>Smith 2020</a></p><p><a href=/g>Brown 2021</a></p></section>"
     "<ul><li><a href=/x>Another article</a></li></ul>",
     "\n\n## References\n\n[Smith 2020](https://news.example/f)\n\n[Brown 2021](https://news.example/g)"),
    ("<section><h2>Related articles</h2><ul><li><a href=/f>Fetch API</a></li></ul></section>", ""),
    ("<div class=sharedaddy><h3>Share this:</h3></div><h3>Good articles to read next</h3><ul><li>Cranes</li></ul>", ""),
    ("<div class=related><a href=/x>More</a></div><p>Subscribe to our letter.</p><h2>Sources</h2><ul><li>Port archive</li></ul>",
     "\n\n## Sources\n\n- Port archive"),
    ("<h2>FAQ</h2><details><summary>Is it open?</summary><p>Yes, daily.</p></details>",
     "\n\n## FAQ\n\nIs it open?\n\nYes, daily.")])
def test_sources_and_questions_behind_the_text(behind, stays):
    got = text(f"<h1>Title</h1><div>{p(ONE, TWO)}</div>{behind}")
    assert got == f"{ONE}\n\n{TWO}{stays}"


def test_a_table_is_never_cut_in_two():
    rows = "".join(f"<tr><td>{x}</td><td><a href=/{i}>notes</a></td></tr>"
                   for i, x in enumerate((ONE, TWO, THREE, "Exam", "End")))
    got = text(f"<h1>Course</h1><table>{rows}</table>")
    assert got.count("|\n") == 5
    assert got.endswith("| Exam | [notes](https://news.example/3) |\n| End | [notes](https://news.example/4) |")


def test_a_short_message_without_its_byline():
    who = "By Jane Smith, Harbour Correspondent of the Times"
    assert text(f"<h1>Title</h1><div>{who}</div><div>3 May 2026</div>{p(ONE)}") == ONE


def test_the_title_of_a_table_of_contents_that_is_not_there():
    assert text(p(ONE) + "<h2>Table of contents</h2><div id=toc></div><h2>North</h2>" + p(TWO)) == f"{ONE}\n\n## North\n\n{TWO}"
    got = text(p(ONE) + "<h2>Contents</h2><ul><li>Two cranes</li><li>One bridge</li></ul>" + p(TWO))
    assert got == f"{ONE}\n\n## Contents\n\n- Two cranes\n- One bridge\n\n{TWO}"


@pytest.mark.parametrize("figure, stays", [
    ("<figure><img src=/i.png><figcaption>The crane</figcaption></figure>", "![](https://news.example/i.png)\n\n"),
    ("<div class=wp-caption><img src=/i.png><p class=wp-caption-text>The crane</p></div>", "![](https://news.example/i.png)\n\n"),
    ("<div class=wp-caption><a href=/i><img src=/i.png></a><p>The crane</p></div>",
     "[![](https://news.example/i.png)](https://news.example/i)\n\n"),
    ("<div class=photo><img src=/i.png></div><div class=photo-credit>Jan Kowal</div>", "![](https://news.example/i.png)\n\n"),
    ("<figure><blockquote>We had no choice.</blockquote><figcaption>Jan Kowal, docker</figcaption></figure>",
     "> We had no choice.\n\nJan Kowal, docker\n\n"),
    ("<figure><pre>make crane</pre><figcaption>Listing 1</figcaption></figure>", "```\nmake crane\n```\n\nListing 1\n\n"),
    ("<table><caption>Cranes</caption><tr><td>1950</td><td>12</td></tr></table>", None),
    ("<div class=code-block-caption>views.py</div><div class=highlight><pre>import crane</pre></div>", None),
    ("<div><figcaption>Table 1. Cranes</figcaption><table><tr><td>1950</td><td>12</td></tr></table></div>", None),
    ("<table><tr><td>1950</td><td>12</td></tr></table><p class=table-caption>Cranes</p>", None),
    ("<img src=/i.png><p class=caption>The crane</p><pre>make crane</pre>",
     "![](https://news.example/i.png)\n\n```\nmake crane\n```\n\n"),
    ("<div class=thumbcaption>The crane</div>", ""),
    ("<h2 id=credits>Credits for the crane</h2>", None),
    ("<section id=tax-credits><h2>Tax credits</h2><p>There are two of them.</p></section>", None),
    ("<div class=credit-card>The card costs nothing.</div>", "The card costs nothing.\n\n"),
    (f"<div class=caption>{'Not the caption of a picture, this is much too long for one. ' * 11}</div>", None)])
def test_captions(figure, stays):
    got = text(p(ONE) + figure + p(TWO))
    if stays is None:
        stays = parse_html(figure, URL).markdown + "\n\n"
        assert len(stays) > 20
    assert got == f"{ONE}\n\n{stays}{TWO}"


def test_short_lines_that_make_up_the_page_are_no_edge_of_it():
    """A programme, a poem, a conversation: only a paragraph about it is long."""
    lines = "".join(f"<div>September {d} 12pm Room {d}</div>" for d in range(1, 9))
    got = text(f"<h1>Series</h1><section>{lines}</section><section>{p(ONE)}</section>")
    assert got.startswith("September 1 12pm Room 1") and got.endswith(ONE) and "Series" not in got
    got = text(f"<h1>Series</h1><section>{p(ONE)}</section><section>{lines}</section>")
    assert got.startswith(ONE) and got.endswith("Room 8")


def test_without_a_paragraph_nothing_is_cut():
    assert text("<h1>Title</h1><div>By Jane</div><p>It is done.</p>") == "# Title\n\nBy Jane\n\nIt is done."
    assert text("") == ""


def test_pictures_of_other_articles_go_with_them():
    teasers = "".join(f'<li><a href=/{i}><img src=/{i}.jpg>Another article</a></li>' for i in range(3))
    got = text(f"<h1>Title</h1><div class=author><img src=/jane.jpg>Jane Smith</div><img src=/crane.jpg>{p(ONE)}"
               f"<figure><img src=/end.jpg></figure><div>Read next</div><div><img src=/ad.jpg></div>"
               f"<div><ul>{teasers}</ul></div>")
    assert got == f"![](https://news.example/crane.jpg)\n\n{ONE}\n\n![](https://news.example/end.jpg)"


def test_where_the_captions_are_the_article():
    """A gallery says all it has to say in them."""
    pictures = "".join(f"<figure><img src=/{i}.jpg><figcaption>{x}</figcaption></figure>"
                       for i, x in enumerate((ONE, TWO, THREE)))
    got = text(f"<h1>Three cranes</h1><p>Pictures of a harbour</p>{pictures}")
    assert all(x in got for x in (ONE, TWO, THREE)) and "Three cranes" not in got


def test_a_list_can_be_the_article():
    entries = "".join(f"<li><h3>Crane {i}</h3><p>{x}</p></li>" for i, x in enumerate((ONE, TWO, THREE)))
    got = text(f"<h1>Three cranes</h1><div>By Jane</div><ol>{entries}</ol><div class=share>Share</div>")
    assert "Three cranes" not in got and "Jane" not in got and "Share" not in got
    assert all(x in got for x in (ONE, TWO, THREE, "Crane 0"))


def test_text_without_paragraphs():
    """Old pages end their paragraphs with <br>, and set a box between them."""
    got = text(f"<h1>Title</h1><div class=date>3 May</div>{ONE}<br><br>{TWO}<div class=box>Box</div>{THREE}<br>The end.")
    assert "Title" not in got and "3 May" not in got and got.startswith(ONE) and got.endswith("The end.")
    assert TWO in got and THREE in got


def test_a_page_in_japanese():
    long = "先日、不正に改造した電話を販売したとして、二十代の男性が逮捕されたというニュースを耳にしました。"
    assert len(long) < 80
    got = text(f"<h1>改造</h1><ul class=meta><li>2016.12.01</li></ul>{p(long, long[::-1])}<div>共有</div>")
    assert got == f"{long}\n\n{long[::-1]}"


def test_the_whole_page_does_not_change_the_article():
    body = "<nav><a href=/>Home</a></nav><h1>Title</h1>" + p(ONE, TWO)
    page = parse_html(f"<body>{body}<footer>Imprint</footer>", URL, whole=True, article=True)
    assert "Home" in page.markdown and "Imprint" in page.markdown and page.article == f"{ONE}\n\n{TWO}"


PIECES = ("<p> </p> <div> </div> <ul><li> </ul> <h1> </h1> <h2> </h2> <figure> <figcaption> </figure> "
          "<table><tr><td> </table> <br> <b> </b> "
          "<blockquote> </blockquote> <img> <span> </span> <article> </article> <time> </time>").split() + [
    "<div class=caption>", "<p class=byline>", "<a href=/x>", "</a>", "<div class='date share'>"]


@pytest.mark.parametrize("seed", range(4))
def test_it_only_leaves_out(seed):
    """Whatever the page: every word of the text of the article is one of the content, in the same order."""
    rng = random.Random(seed)
    for _ in range(300):
        html, n = "", 0
        for _ in range(rng.randint(3, 30)):
            html += rng.choice(PIECES)
            if rng.random() < .6:
                many = rng.choice((1, 3, 25))
                html += " " + " ".join(f"w{n + i}" for i in range(many)) + rng.choice((" ", ". ", " 2026 "))
                n += many
        page = parse_html(html, URL, article=True)
        rest = iter(re.findall(r"w\d+", page.markdown))
        assert all(word in rest for word in re.findall(r"w\d+", page.article)), html
        assert not page.markdown or page.article, html


def ld(*headlines: str) -> str:
    return "".join('<script type="application/ld+json">{"@context":"https://schema.org","@type":"NewsArticle",'
                   f'"headline":"{h}","datePublished":"2026-05-03",'
                   '"author":{"@type":"Person","name":"Jane Smith"}}</script>' for h in headlines)


def page_of(*headlines: str) -> bytes:
    return answer(200, (f"<html><head>{ld(*headlines)}</head><body><main><h1>{headlines[0]}</h1><p class=byline>By Jane Smith</p>"
                        f"{p(ONE, TWO)}</main></body></html>").encode(), "text/html")


def test_the_actor_stores_the_text_of_the_article(storage):
    with RawSite({"/": page_of("The cranes")}) as site:
        [item] = items(storage, run(storage, "articles", {"startUrls": [site.base + "/"], "includeText": True, "maxDepth": 0}))
    assert item["headline"] == "The cranes" and item["markdown"] == f"{ONE}\n\n{TWO}"


def test_of_a_page_with_several_articles_the_actor_stores_the_content(storage):
    with RawSite({"/": page_of("The cranes", "The museum")}) as site:
        found = items(storage, run(storage, "articles", {"startUrls": [site.base + "/"], "includeText": True, "maxDepth": 0}))
    assert [i["headline"] for i in found] == ["The cranes", "The museum"]
    assert {i["markdown"] for i in found} == {f"# The cranes\n\nBy Jane Smith\n\n{ONE}\n\n{TWO}"}
