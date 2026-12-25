"""The text of an article alone, without what a page sets around it.

    text = ArticleText(main, titles)    main: the content of the page, a content.Main; titles: what the page is called
    text.element, text.gone             what it stands in, and what is left out: as those of Main

The content of a page is what its readers see, with the headline, the byline, the date and the captions of the
pictures. These are data about an article. Its text stands in its paragraphs, so everything is settled by where the
first of them is and where the last:

    before the first        goes what stands above the text. It ends, seen from the paragraph, at the first line that
                            is no part of a text: the headline, a date, a name, a button. A standfirst as long as a
                            paragraph stays, and so does what the article says in short
    behind the last         goes everything from the first such line on, but for the sources
    between the first two   goes a line about the article
    anywhere                go the captions of pictures, unless they are most of what the page says

A line is a run of text that no block interrupts; a list, a table and a quote are one each, and so is a picture. The
rules and their numbers were weighed on the development part of the public set that bench/content/README.md describes.
"""
from __future__ import annotations

import re

from .content import _HOLDS, _NAME_SPLIT, _OWN_LINE, HEADINGS, MAX_NAMES, Main
from .stopping import pause
from .tree import NOT_TEXT, Node

PARAGRAPH = 80          # characters outside of links; what is shorter can be a line about the article
_ABOUT = 150            # such a line is no longer than this,
_SAYS_SO = 100          # and than this, when only its words tell it,
_REST = 20              # and with a date in it than so many letters beside the date
_BYLINE = 300           # a line with a name such as "byline", an author and a date is no paragraph up to this length
_PART = 5               # a name inside a line speaks for all of it from the fifth part of its text on; in a sentence from half
_BESIDE = 40            # a paragraph next to the first one that says this much belongs to it
_LABEL = 40             # "Table of contents", "Key points", "References": no longer than this
_CAPTION = 600          # an element with such a name and more text than this is no caption
_EDGE = 5               # what stands before or behind the text is at most the fifth part of it all,
_FEW = 4                # not counting its title and so many lines about the article: a short message has them too

_ONE = frozenset(("ul", "ol", "dl", "table", "blockquote", "pre", "figure"))    # one line, however many it has
_LISTS = frozenset(("ul", "ol", "dl"))
_PARTS = frozenset((*HEADINGS, "article", "section"))           # but not if it has parts such as these
_QUOTED = frozenset(("table", "pre", "blockquote"))             # the caption of these says what they are, or who said it
_PICTURES = frozenset(("img", "picture"))

_CAPTIONS = frozenset(("caption", "figcaption", "credit", "credits", "cutline"))
_NAMES = frozenset((
    "byline", "author", "authors", "date", "dateline", "time", "timestamp", "meta", "metadata", "published", "posted",
    "updated", "category", "categories", "tags", "kicker", "eyebrow", "share", "sharing", "social", "breadcrumb", "info",
    "credit", "credits", "readtime"))
_BOXES = frozenset(("alert", "admonition", "callout", "note", "notice", "tip", "hint", "warning"))      # with "info": a note

# --- what the words of a line say, in the languages most pages are written in
_MONTH = "(?:%s)" % "|".join((
    "january|february|march|april|may|june|july|august|september|october|november|december",
    "jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec",
    "januar|jänner|februar|märz|mai|juni|juli|oktober|dezember|mrz|okt|dez",
    "januari|februari|maart|mei|augustus|mrt",
    "stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|października|listopada|grudnia",
    "styczeń|luty|marzec|kwiecień|maj|czerwiec|lipiec|sierpień|wrzesień|październik|listopad|grudzień",
    "sty|lut|kwi|cze|lip|wrz|paź|gru",
    "enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre|ene|abr|ago|dic",
    "janvier|février|mars|avril|juin|juillet|août|septembre|octobre|novembre|décembre|janv|févr|avr|juil|déc",
    "gennaio|febbraio|aprile|maggio|giugno|luglio|settembre|ottobre|dicembre|giu|lug|ott",
    "janeiro|fevereiro|março|maio|junho|julho|setembro|outubro|novembro|dezembro|fev"))
_WHEN = re.compile(
    rf"\b\d\d?(?:st|nd|rd|th|er|\.)?[ -](?:de |of )?{_MONTH}\b|\b{_MONTH}[.,]?[ -]\d|"         # 3 May, May 3, 3. Mai
    r"\b\d\d?\.? [^\W\d_]{3,}\.?,? (?:19|20)\d\d\b|"                      # and in any language 3 května 2026
    r"\b(?:19|20)\d\d[-./]\d\d?[-./]\d\d?(?!\d)|\b\d\d?[-/]\d\d?[-/]\d\d(?:\d\d)?\b|\b\d\d?\.\d\d?\.(?:19|20)\d\d\b|"
    r"\b\d{4} ?[年년]|\b(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)|\b\d\d?(?:\.\d\d)? ?(?:am|pm|uhr)\b|"
    r"\b(?:ago|temu)\b|\b(?:vor|hace|il y a) \d|\bmin(?:ute)?s?\.? read\b", re.I)
_DATED = re.compile(rf"\b(?:{_MONTH}|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|min(?:ute)?s?|read|"
                    r"hours?|days?|ago|temu)\b|\d(?:st|nd|rd|th|am|pm)\b", re.I)
_BY = re.compile(r"(?:(by)|von|par|por|di|door)\b[ :]*(.*)", re.I)
_WORD = re.compile(r"\b[^\W\d_A-Z]{4}")                         # "Von Hamburg nach Rio" is no byline
_SAYS = re.compile(
    r"(?:(?:last|originally|first|article|page|story|ostatnia|zuletzt) )?(?:posted|published|updated|written|filed|edited|"
    r"reviewed|modified|opublikowano|dodano|aktualizacja|zaktualizowano|veröffentlicht|aktualisiert|publié|mis à jour|"
    r"publicado|actualizado|atualizado|pubblicato|aggiornato|gepubliceerd|bijgewerkt)\b|"
    r"(?:source|photos?|image|words|text|author|authors|date|reading time|autor|autorka|tekst|zdjęcie|źródło|data|"
    r"foto|quelle|datum|lesezeit|auteur|crédit|fuente|fonte|autore)(?: (?:by|via|credits?|courtesy)\b| ?[:(/]|$)|fot\.", re.I)
_LABELLED = re.compile(r"[^\W\d_][^:|]*: ")                     # "When: 3 May" tells about something else
_ENDS = (".", "!", "?", ":", "…", "。", "！", "？", "：", "؟", "।")
_NOTE = re.compile(r"\[\w{1,3}\]")                              # He was born in 1932.[1]
_CLOSING = " \"'”’»)]›¹²³"
_WIDE = re.compile("[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")      # a character of these says as much as two letters

_CONTENTS = frozenset((
    "table of contents", "contents", "in this article", "in this guide", "on this page", "jump to", "jump to section",
    "spis treści", "w tym artykule", "inhalt", "inhaltsverzeichnis", "sommaire", "table des matières", "índice", "indice"))
_SOURCES = frozenset((
    "references", "sources", "bibliography", "works cited", "footnotes", "notes", "further reading", "see also",
    "external links", "additional resources", "other resources", "related resources", "resources", "links",
    "przypisy", "bibliografia", "źródła", "zobacz też", "zobacz także", "linki zewnętrzne", "literatura",
    "einzelnachweise", "quellen", "literatur", "siehe auch", "weblinks", "références", "sources et références",
    "bibliographie", "voir aussi", "liens externes", "referencias", "bibliografía", "véase también",
    "enlaces externos", "fonti", "note", "voci correlate", "referências", "ver também"))
_SITE = re.compile(r" [-|\u2013\u2014\u00b7•»/:]+ | ?[|»•] ?")


# what was left out of the content, and stands behind the text of an article
_OVER = frozenset(("links", "share", "sharedaddy", "jp-relatedposts", "social", "related", "recommended", "recommendations",
                   "comments", "comment", "respond", "author", "footer", "behind"))


def _names(n: Node) -> set:
    """The names in the class and the itemprop of an element, and the parts of each. Not in its id: that is often made of
    the words of a heading, <h2 id="tax-credits">."""
    out = set()
    for key in ("class", "itemprop"):
        for name in n.attrs.get(key, "")[:MAX_NAMES].lower().split()[:20]:
            parts = [p for p in _NAME_SPLIT.split(name) if p]
            out.add(name)
            out.update(parts[1:] if parts[:1] in (["credit"], ["credits"]) else parts)      # "credit-card"
    return out


def _is_named(n: Node) -> bool:
    """Do the names of an element say that it is about the article?"""
    names = _names(n) & _NAMES
    return bool(names) and (names != {"info"} or _BOXES.isdisjoint(_names(n)))


def _length(text: str) -> int:
    return len(text.strip()) + (0 if text.isascii() else len(_WIDE.findall(text)))


def _says(n: Node) -> int:
    """How many characters of text stand right in an element, not in one inside it."""
    return sum([_length(c) for c in n.children if isinstance(c, str)])


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _called(titles) -> set:
    """How a line can say the name of the page: as one of its titles, or as the longest part of one, without the site."""
    said = {_key(x) for title in titles for x in (title, max(_SITE.split(" ".join(title.split())), key=len))}
    return {key for key in said if key.count(" ") > 1 or len(_WIDE.findall(key)) > 5}


def _is_sentence(text: str) -> bool:
    return _NOTE.sub("", text).rstrip(_CLOSING).endswith(_ENDS)


def _who(text: str) -> bool:
    """Does it begin with a name behind "by", or with a word such as "Updated"?"""
    by = _BY.match(text)
    if by and (not by[2] or by[2][0] == "@" or by[2][0].isupper() and (by[1] or not _WORD.search(by[2]))):
        return True
    return _SAYS.match(text) is not None


def _who_or_when(text: str) -> bool:
    """Do the words say it: an author, a right, or a date with next to nothing beside it?"""
    if _who(text) or "©" in text:
        return True
    return (_WHEN.search(text) is not None and not _LABELLED.match(text)
            and (any(c in text for c in "|•·") or sum(map(str.isalpha, _DATED.sub(" ", text))) <= _REST))


def _above(nodes) -> set:
    """The ids of all elements that one of them stands in."""
    out = set()
    for n in nodes:
        n = n.parent
        while n is not None and id(n) not in out:
            out.add(id(n))
            n = n.parent
    return out


class _Line:
    """nodes: the elements that hold it and nothing else, none where bare text stands beside a block; home: the element
    it stands in; tag: that of the element that holds it, "" for a part of one; own, links, jumps: characters outside of
    links, in links, and in those of them that lead to a place on this page, none of all for a picture; about: does a
    name or a <time> say that it is about the article; text: how it begins."""
    __slots__ = ("nodes", "home", "tag", "own", "links", "jumps", "about", "text")

    def __init__(self, nodes: list, home: Node, tag: str, about: bool):
        self.nodes, self.home, self.tag, self.about = nodes, home, tag, about
        self.own, self.links, self.jumps, self.text = 0, 0, 0, ""

    def says(self, names, most: int = _LABEL) -> bool:
        """Is it one of these names and nothing else?"""
        return 0 < self.own + self.links <= most and _key(self.text) in names

    def is_about(self, links: bool = True) -> bool:
        """Is it about the article: who, when, where it is filed? links: or does it only lead somewhere else?"""
        size = self.own + self.links
        if size > _ABOUT or self.tag == "pre":
            return False
        sentence = _is_sentence(self.text)
        if self.about or links and self.links > self.own and not (sentence and (self.own > 2 or self.jumps)):
            return True
        return size < _SAYS_SO and not sentence and _who_or_when(self.text)

    def is_byline(self) -> bool:
        """Is it about the article, although it is as long as a paragraph?"""
        size = self.own + self.links
        return self.about and self.tag != "pre" and (
            size <= _ABOUT and not _is_sentence(self.text)
            or size <= _BYLINE and _who(self.text) and _WHEN.search(self.text) is not None)


class ArticleText:
    def __init__(self, main: Main, titles=()):
        self.element, self.gone, self._main = main.element, dict(main.gone), main
        nodes = self._shown()
        self._captions(nodes)
        lines = self._lines()
        if 2 * sum(line.own + line.links for line in lines) < sum(map(_says, nodes)):
            self.gone = dict(main.gone)
            lines = self._lines()
        paragraphs = [i for i, line in enumerate(lines) if self._is_paragraph(line)]
        first = self._first(lines, [i for i in paragraphs if lines[i].tag not in _LISTS])
        if first is None:
            return
        self._before(lines, first, _called(titles))
        second = next((i for i in paragraphs if i > first), first)
        self._leave_out([line for line in lines[first + 1:second]
                         if line.tag not in HEADINGS and line.is_about(links=False)], "about")
        self._behind(lines, first, paragraphs[-1])
        self._leave_out([line for line, then in zip(lines, [*lines[1:], None])
                         if line.says(_CONTENTS) and (then is None or then.tag not in _LISTS and then.links <= then.own)],
                        "contents")

    def _leave_out(self, lines: list, why: str) -> None:
        for line in lines:
            for n in line.nodes:
                self.gone[id(n)] = why

    def _kids(self, n: Node) -> list:
        return [c for c in n.children if isinstance(c, Node) and c.tag not in NOT_TEXT and id(c) not in self.gone]

    def _shown(self) -> list:
        """All elements that are not left out, in the order of the page."""
        out, stack = [], [self.element]
        while stack:
            n = stack.pop()
            out.append(n)
            if not len(out) % 5000:
                pause()
            stack.extend(reversed(self._kids(n)))
        return out

    def _captions(self, nodes: list) -> None:
        """Leave out what a <figcaption> or an element named so says about a picture. The picture stays."""
        pictures = _above([n for n in nodes if n.tag in _PICTURES]).union(id(n) for n in nodes if n.tag in _PICTURES)
        quotes = [n for n in nodes if n.tag in _QUOTED]
        quoted = {id(n) for n in nodes if n.tag == "figure"} & _above(quotes)
        titled = _above([n for n in nodes if n.tag in HEADINGS])
        alone, asked = set(map(id, quotes)), set()      # a table, and what holds it and nothing else
        for n in quotes:
            n = n.parent
            while n is not None and id(n) not in alone and id(n) not in asked:
                asked.add(id(n))                # thousands of quotations can stand in one element
                if len(self._kids(n)) != 1 or _says(n):
                    break
                alone.add(id(n))
                n = n.parent
        stack = [(self.element, False, False)]
        while stack:
            n, named, kept = stack.pop()        # named: it stands in a caption; kept: in that of a table, code or a quote
            kept = kept or id(n) in quoted
            if not named and not kept and id(n) not in titled and n.tag not in ("table", "caption", "pre", "body", *HEADINGS):
                named = n.tag == "figcaption" or n is not self.element and self._main._size(n).chars <= _CAPTION and any(
                    x in _CAPTIONS or x.endswith("caption") for x in _names(n))
            if named and n.tag not in _PICTURES and (id(n) not in pictures or _says(n)):
                self.gone[id(n)] = "caption"
                continue
            kids = self._kids(n)
            for at in range(len(kids) - 1, -1, -1):
                c = kids[at]
                table = id(c) not in pictures and (
                    at + 1 < len(kids) and id(kids[at + 1]) in alone and not (at and id(kids[at - 1]) in pictures)
                    or at > 0 and id(kids[at - 1]) in alone)
                stack.append((c, named, kept or table))

    # --- the lines of the page

    def _lines(self) -> list:
        nodes, running = self._shown(), self._main.running
        says = [n for n in nodes if n.tag == "img" or _says(n)]
        says = _above(says).union(map(id, says))
        blocks = _above([n for n in nodes if n.tag in _HOLDS])
        parted = _above([n for n in nodes if n.tag in _PARTS])
        lines, stack, self._over = [], [(self.element, False)], set()       # before which lines a share bar or the like stood
        while stack:
            n, about = stack.pop()
            if n is None:
                self._over.add(len(lines))
                continue
            if isinstance(n, _Line):
                lines.append(self._read(n))
                continue
            found, run = [], []                 # blocks, and runs of what stands between them
            for c in [*n.children, None]:
                if isinstance(c, str):
                    if c.strip():
                        run.append(c)
                    continue
                if c is not None:
                    if self.gone.get(id(c)) in _OVER:
                        found += [run, None] if run else [None]
                        run = []
                    if c.tag in NOT_TEXT or id(c) in self.gone:
                        continue
                    if c.tag not in _OWN_LINE and id(c) not in blocks:
                        if id(c) in says:
                            run.append(c)
                        continue
                if run:
                    found.append(run)
                    run = []
                if c is not None and id(c) in says:
                    found.append(c)
            todo, single = [], len(found) - found.count(None) == 1
            for c in found:
                if c is None:
                    todo.append((None, False))
                elif isinstance(c, Node):
                    if c.tag in _ONE and id(c) not in parted and (
                            2 * running.get(id(c), 0) <= running.get(id(self.element), 0)
                            or c.tag == "table" and self._main.of_data(c)):
                        todo.append((_Line([c], n, c.tag, about), False))
                    else:
                        todo.append((c, about or self._main._size(c).chars <= _ABOUT and _is_named(c)))
                elif single and n is not self.element:
                    todo.append((_Line([n], n.parent, n.tag, about), False))
                else:
                    line = _Line([] if any(isinstance(x, str) for x in c) else c, n, "", about)
                    line.text = c               # what to read, when no element holds it
                    todo.append((line, False))
            stack.extend(reversed(todo))
        return lines

    def _read(self, line: _Line) -> _Line:
        """Count what it says."""
        stack, said, room, named = [(c, 0, False) for c in reversed(line.text or line.nodes)], [], _BYLINE, 0
        while stack:
            c, link, about = stack.pop()        # link: 1 in a link, 2 in one to a place on this page
            if isinstance(c, str):
                size = _length(c)
                if link:
                    line.links += size
                    line.jumps += size if link > 1 else 0
                else:
                    line.own += size
                named += size if about else 0
                if room >= 0:
                    said += [" ", c] if said and said[-1][-1:].isalnum() and (c[:1].isupper() or c[:1].isdigit()) else [c]
                    room -= size
            elif c.tag not in NOT_TEXT and id(c) not in self.gone:
                about = about or c.tag == "time" or room >= 0 and _is_named(c)
                if c.tag == "a":
                    link = link or 1 + c.attrs.get("href", "").startswith("#")
                stack.extend([(x, link, about) for x in reversed(c.children)])
        line.text = " ".join("".join(said).split())
        if named and not line.about:
            line.about = line.own + line.links <= (2 if _is_sentence(line.text) else _PART) * named
        return line

    def _is_paragraph(self, line: _Line) -> bool:
        if line.tag in _ONE:
            return self._main.running.get(id(line.nodes[0]), 0) >= PARAGRAPH
        return line.tag not in HEADINGS and line.own >= PARAGRAPH and not line.is_byline()

    # --- where the text begins and ends

    @staticmethod
    def _first(lines: list, paragraphs: list) -> int | None:
        """The first paragraph of the text. A notice above the headline is none of it."""
        titles = [i for i, line in enumerate(lines) if line.tag == "h1"]
        behind = [i for i in paragraphs if len(titles) == 1 and i > titles[0]]
        if (behind and len(paragraphs) - len(behind) < 3
                and _EDGE * sum(line.own for line in lines[:titles[0]]) <= sum(line.own for line in lines)):
            return behind[0]
        return paragraphs[0] if paragraphs else None

    @staticmethod
    def _goes_on(line: _Line, before: bool) -> bool:
        """Can it be a part of the text, when it stands before the first paragraph or behind the last?"""
        if line.tag in HEADINGS:
            return line.tag != "h1" and (not before or line.links <= line.own)
        if line.tag == "summary" and not before:
            return True                         # a question, and below it the answer
        if not line.own and not line.links:
            return True                         # a picture says nothing about that
        return (line.tag == "p" or line.tag in _ONE or not line.nodes) and not line.is_about()

    def _before(self, lines: list, first: int, called: set) -> None:
        paragraph = lines[first]
        beside = [line.home is paragraph.home and line.tag in ("p", paragraph.tag or "p") and line.own >= _BESIDE
                  and not line.is_about() for line in lines[:first]]
        titles = [i for i in range(first) if lines[i].tag == "h1"]
        parts = {b for a, b in zip(titles, titles[1:]) if any(beside[a:b])}     # an <h1> with text above it is one of several
        above, ended, points, out, sure = False, False, False, [], []
        for i in range(first - 1, -1, -1):
            line = lines[i]
            title = i not in parts and (line.tag == "h1" or line.tag not in _ONE and line.says(called, _BYLINE))
            above, ended = above or title, ended or title or i not in parts and not self._goes_on(line, True)
            title_of = points                   # "Key points", above such a list, stays with it
            points = (line.tag in _LISTS and line.own >= PARAGRAPH and line.own > line.links and i > 0
                      and lines[i - 1].tag in HEADINGS[1:] and lines[i - 1].own <= _LABEL)
            standfirst = beside[i] or points or title_of or line.tag in HEADINGS[1:] and line.own >= PARAGRAPH
            if ended and line.nodes and (above or not standfirst):
                (sure if title else out).append(line)
        self._leave_out(sure + self._if_an_edge(out, lines), "before")

    def _behind(self, lines: list, first: int, last: int) -> None:
        paragraph, ended, sources, out, rest = lines[last], False, None, [], []
        several = any(line.tag == "h1" and line.home is paragraph.home for line in lines[first:last])
        for i, line, then in zip(range(last + 1, len(lines)), lines[last + 1:], [*lines[last + 2:], None]):
            ended = ended or i in self._over
            if then is not None and line.says(_SOURCES):
                ended, sources = False, then.home
            # a list or a paragraph next to the last one can be all links: its sources
            beside = line.home in (paragraph.home, sources) and (line.tag in ("p", paragraph.tag or "p") or line.tag in _ONE)
            title = several and line.tag == "h1" and line.home is paragraph.home
            ended = ended or line.tag != "summary" and not beside and not title and not self._goes_on(line, False)
            (out if ended and line.nodes else rest).append(line)
        while out and rest and rest[-1].tag in HEADINGS:        # of what was left out
            out.append(rest.pop())
        self._leave_out(self._if_an_edge(out, lines), "behind")

    @staticmethod
    def _if_an_edge(out: list, lines: list) -> list:
        """What makes up so much of the page is no edge of the text, but a part of it that is written in short lines."""
        sure = [line for line in out if line.is_about(links=False)]
        if len(sure) > _FEW:
            sure = []
        rest = [line for line in out if line not in sure]
        return out if _EDGE * sum(line.own for line in rest) <= sum(line.own for line in lines) else sure
