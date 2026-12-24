"""markup.py tells tags from text as the HTML standard does, in every Python the same."""
import pathlib
import time

import pytest

import ww_scraper
from ww_scraper.actors._api import html_to_text
from ww_scraper.extract import parse_html
from ww_scraper.markup import Markup, attribute_value
from ww_scraper.usage import scan_head


class Heard(Markup):
    def __init__(self, cdata=False):
        self.said, self.cdata = [], cdata

    def start(self, tag, attrs, ends):
        self.said.append(f"<{tag}{''.join(f' {k}={v}' for k, v in attrs.items())}{'/' * ends}>")

    def end(self, tag):
        self.said.append(f"</{tag}>")

    def text(self, data):
        self.said.append(data)

    def raw_text(self, tag, data):
        self.said.append(f"{tag}:{data}")

    def doctype(self, text):
        self.said.append(f"!{text}")

    def takes_cdata(self):
        return self.cdata


def heard(page, **how):
    m = Heard(**how)
    m.parse(page)
    return m.said


@pytest.mark.parametrize("page, said", {
    "a<b>c</b>d": ["a", "<b>", "c", "</b>", "d"],
    "1 < 2 <3 <- 4<": ["1 < 2 <3 <- 4<"],
    "a</": ["a</"],
    "a</>b</ c>d": ["a", "b", "d"],
    "<P Class=A\tID='b'\nx>": ["<p class=A id=b x=>"],
    "<a b=1 B=2 c>": ["<a b=1 c=>"],                                # the first one counts
    "<a b = c d= 'e' f =g>": ["<a b=c d=e f=g>"],
    """<a b="1"c='2'd>""": ["<a b=1 c=2 d=>"],
    "<a b='>' c=\">\">d": ["<a b=> c=>>", "d"],
    "<a 'b>c'>": ["<a 'b=>", "c'>"],                                # a quotation mark in a name is a letter
    "<a =b=c \"d\"=e>": ["<a =b=c \"d\"=e>"],
    "<a b=c'd\"e>": ["<a b=c'd\"e>"],
    "<a b=>c": ["<a b=>", "c"],
    "<br/><br /><br / ><a b=c/><a b='c'/>": ["<br/>", "<br/>", "<br>", "<a b=c/>", "<a b=c/>"],
    "<a/b/c=d>": ["<a b= c=d>"],
    "</p x='>' y>z": ["</p>", "z"],
    "<\u017fcript>a": ["<\u017fcript>a"],                           # begins with a letter only in ASCII
    "<lin\u212a A\u0130=b>": ["<lin\u212a a\u0130=b>"],
    "<a\0b c\0=d\0>": ["<a\ufffdb c\ufffd=d\0>"],
    "a<b": ["a"], "a<b c": ["a"], "a<b c=": ["a"], "a<b c='d>e": ["a"], "a<b c = \"d>e": ["a"], "a</b": ["a"],      # there the page ends
    "a<!--b>c-->d<!-->e<!--->f<!--g--!>h<!---->i<!-- - -- > -->j": ["a", "d", "e", "f", "h", "i", "j"],
    "a<!--b": ["a"], "a<!b>c<!>d<?e f?>g<!-h>i<!DocType html>j": ["a", "c", "d", "g", "i", "!DocType html", "j"],
    "<!doctype": ["!doctype"], "<!b": [], "<?b": [],
    "a<![CDATA[b]]>c>d": ["a", "c>d"],
    "&lt;b&gt; &amp;amp; &copy2 &notit; &#65;&#x42&#0;&unknown;": ["<b> &amp; \u00a92 \u00acit; AB\ufffd&unknown;"],
    "a\r\nb\rc<pre x='\r\n'>\r\n": ["a\nb\nc", "<pre x=\n>", "\n"],
    # no tags in these, up to their own end tag
    "<title>a<b>&amp;</titles></title >c": ["<title>", "title:a<b>&</titles>", "</title>", "c"],
    "<textarea>a</p></TextArea\n>c": ["<textarea>", "textarea:a</p>", "</textarea>", "c"],
    "<style>a<b>&amp;</style/>c": ["<style>", "style:a<b>&amp;", "</style>", "c"],
    "<script></script><xmp><p></xmp>": ["<script>", "</script>", "<xmp>", "xmp:<p>", "</xmp>"],
    "<noscript><p>a</noscript>": ["<noscript>", "noscript:<p>a", "</noscript>"],
    "<iframe>a</iframe": ["<iframe>", "iframe:a</iframe"],
    "<script>a<!--b</script>c": ["<script>", "script:a<!--b", "</script>", "c"],
    "<script><!--<script>a</script>b--></script>c": ["<script>", "script:<!--<script>a</script>b-->", "</script>", "c"],
    "<script><!--<script>a--></script>c": ["<script>", "script:<!--<script>a-->", "</script>", "c"],
    "<script><!--><script></script>c": ["<script>", "script:<!--><script>", "</script>", "c"],
    "<script><!--<scripts></script>c": ["<script>", "script:<!--<scripts>", "</script>", "c"],
    "<script><!--<script>a</script>b": ["<script>", "script:<!--<script>a</script>b"],
    "<plaintext>a</plaintext>&amp;": ["<plaintext>", "plaintext:a</plaintext>&amp;"],
}.items())
def test_tags_and_text_are_told_apart(page, said):
    assert heard(page) == said


def test_character_data_is_text_where_the_page_is_xml():
    assert heard("a<![CDATA[b<c>&amp;]]>d<![CDATA[]]>e<![CDATA[f", cdata=True) == ["a", "b<c>&amp;", "d", "e", "f"]


@pytest.mark.parametrize("written, value", {
    "?a=1&section=2&region=3&copy=4&current=5&timestamp=6&note=7": "?a=1&section=2&region=3&copy=4&current=5&timestamp=6&note=7",
    "&copy &copy; &copy/ &copy": "\u00a9 \u00a9 \u00a9/ \u00a9",
    "&copyright &copy2 &notit; &notin; &not;in": "&copyright &copy2 &notit; \u2209 \u00acin",
    "?a=1&amp;b=2&amp;section=3": "?a=1&b=2&section=3",
    "&#65&#66;&#x43=&#X44;&#;&;&": "ABC=D&#;&;&",
    "&unknown; &unknown": "&unknown; &unknown",
}.items())
def test_a_link_keeps_its_parameters(written, value):
    assert attribute_value(written) == value


def test_pages_behind_such_links_are_found():
    names = "section copy region reg timestamp times current parameter para note not micro degree yen".split()
    page = parse_html("".join(f'<a href="/list?a=1&{n}=2">x</a>' for n in names), "https://a.test/")
    assert [link["url"] for link in page.links] == [f"https://a.test/list?a=1&{n}=2" for n in names]


def test_nothing_in_the_package_reads_pages_with_the_parser_of_this_python():
    """What it makes of a page differs between patch releases."""
    folder = pathlib.Path(ww_scraper.__file__).parent
    assert [p.name for p in folder.rglob("*.py") if "HTMLParser" in p.read_text(encoding="utf-8")] == []


def test_signals_are_read_up_to_the_body_and_in_noscript():
    scan = scan_head("""<title>x<meta name=robots content=nofollow></title><noscript><meta name=ROBOTS content=noindex></noscript>
        <!--<meta name=robots content=none>--><meta name=tdm-reservation content=" 1 "><link rel="license next" href="/l?a&copy=1">
        <script>"<meta name=robots content=noarchive>"</script></head><body><meta name=robots content=nosnippet>""")
    assert (scan.robots, scan.tdm, scan.licenses) == (["noindex"], {"tdm-reservation": "1"}, [("/l?a&copy=1", "")])


def test_a_fragment_becomes_text():
    assert html_to_text("<p>a &amp; b<br>c<style>x{}</style><ul><li>d<script>'<p>'</script></ul>1 < 2") == "a & b\nc\n\nd\n1 < 2"


@pytest.mark.parametrize("piece", ["<", "</", "<a ", "<a b='", "<a b=\"", "<a b", "<a =", "<a b= ", "<!--", "<!---", "<!", "<![CDATA[", "<?", "<title>", "<title></title",
                                   "<script>", "<script><!--<script>", "<script><!--</script>", "&", "&a", "&#", "<a b=&copy", "<a " + "b " * 50 + ">", "\r", "<a/", "</a b='"])
def test_the_time_grows_with_the_page_only(piece):
    page = piece * (1_500_000 // len(piece))
    t = time.process_time()
    for cdata in (False, True):
        m = Markup()
        m.takes_cdata = lambda cdata=cdata: cdata
        m.parse(page)
        m.parse(page + ">")
    assert time.process_time() - t < 20
