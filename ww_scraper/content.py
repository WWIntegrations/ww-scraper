"""Which part of a page is its content, and which blocks in it are something else.

    main = Main(root, url)
    main.element    the element the content stands in: <main>, an <article>, or the whole <body>
    main.gone       id(element) -> why a block of it is left out: a menu, a notice about cookies, other pages

WholePage(root) has the same two for the whole <body>, with nothing left out.

Everything is settled by how much there is to read: running text counts most, links least. <main> is the
content only if it holds a fair share of the page, and a block named "comments" or "widget" is furniture
only while it does not hold the page itself. In a forum the comments are the page, and a site builder
calls every paragraph a widget.

The rules and their numbers were weighed on the development part of a public set of real pages whose
content people have marked: bench/content/README.md says which, and how to measure a change.
"""
from __future__ import annotations

import re
from collections import Counter

from .stopping import pause
from .tree import DROP, NOT_TEXT, Node

BLOCKS = {"p", "div", "section", "article", "main", "body", "header", "figure",
          "figcaption", "address", "details", "summary", "dl", "dt", "dd", "center"}
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
# where a run of text ends; all but the last two hold other elements
_OWN_LINE = BLOCKS | DROP | {
    *HEADINGS, "li", "ul", "ol", "menu", "dir", "table", "tbody", "thead", "tfoot", "tr", "td", "th", "caption",
    "blockquote", "pre", "listing", "legend", "fieldset", "hgroup", "search", "#root", "hr", "br"}
_HOLDS = _OWN_LINE - {"hr", "br"}

# --- names of furniture ----------------------------------------------------------------
# Page furniture named in class or id. A name counts when it is a whole class/id token or
# the first or last part of one split on "-" and "_": "sidebar", "cookie-notice",
# "yarpp-related" and "comments-area" count, "content-sidebar-wrap" (a theme's wrapper around
# content and sidebar) does not.
_NAMES = frozenset((
    "sidebar", "widget", "widgets", "cookie", "cookies", "consent", "gdpr", "newsletter",
    "subscribe", "subscription", "comments", "comment", "respond", "reviews", "related", "breadcrumb",
    "breadcrumbs", "advert", "advertisement", "ad", "ads", "sponsored", "promo", "popup", "popover",
    "modal", "tooltip", "social", "navbar", "nav", "navigation", "toolbar", "footer", "masthead", "pagination",
    "pager", "skip", "signature", "disclaimer", "legal", "latest", "recent", "trending", "popular", "upsell",
    "upsells", "recommended", "recommendations", "author"))
# only as a whole token: "market-share" is no share bar
_TOKENS = frozenset((
    "header", "site-header", "global-header", "share",
    # the menus of a wiki, "[edit]", "^ a b c" before a note, the categories
    "mw-portlet", "mw-indicators", "mw-editsection", "mw-cite-backlink", "catlinks", "printfooter",
    # who wrote a message, in the forum programs most in use
    "message-user", "message-cell--user", "postprofile", "user-info", "user-details", "userinfo", "poster",
    # "Like this", "Share this" and "Related" under a post, "Click to expand" under a quote
    "sharedaddy", "jp-relatedposts", "bbcodeblock-expandlink", "bbcodeblock-shrinklink",
    # what is not printed, and what only a screen reader says
    "no-print", "noprint", "hidden-print", "hide-for-print", "d-print-none", "print:hidden",
    "sr", "sr-only", "screen-reader-text", "screen-reader-only", "visually-hidden", "visuallyhidden"))
# "menu" names a navigation menu and a restaurant's menu alike: only a block mostly made of
# links counts
_LINKY = frozenset(("menu",))
_ROLES = frozenset(("navigation", "banner", "contentinfo", "complementary", "search",
                    "dialog", "alertdialog", "menubar", "toolbar", "doc-toc"))
_NAME_SPLIT = re.compile(r"[-_]+")
MAX_NAMES = 5000        # characters of a class or an id that are read
_TALK = frozenset(("comment", "comments", "respond"))
# "By Jane Smith, 3 May" is a part of the article, a box about the author is not
_BYLINE = 200
# Never the content, however long: only a page with nothing else to read is written from such a block.
_NEVER_TAGS = frozenset(("nav", "footer", "dialog", "select", "button", "textarea"))
_NEVER = frozenset((
    "footer", "contentinfo", "dialog", "alertdialog", "modal", "popup", "nav", "navbar", "navigation", "banner",
    "complementary", "menubar", "toolbar", "cookie", "cookies", "consent", "gdpr", "site-header", "global-header"))

# --- how much is enough ----------------------------------------------------------------
_RUNNING = 60           # characters outside links: a run of text at least this long is a sentence, not a label
_FAIR = 0.3             # the least share of the page that <main> or an <article> holds
_ENOUGH = 1200          # characters of running text beside the comments: then the page has a content without them
_LITTLE = 400           # the weight of a page that says next to nothing
_CORE = 0.8             # the share of the running text that makes an element the body of the page
_BODY = 800             # characters of running text on a page that has a body to speak of
_REPEATED = 300         # characters of running text that say the same twice by no coincidence
_LABEL = 40             # the longest title of a table of contents
_GROUPS = ("thead", "tbody", "tfoot")
# what stands over an ad, and is left alone where the ad does not come
_AN_AD = frozenset((
    "ad", "ads", "advert", "adverts", "advertisement", "advertisements", "sponsored", "anzeige", "werbung", "reklama",
    "publicit\u00e9",
    "publicidad", "publicidade", "pubblicit\u00e0", "advertentie", "annons", "annonse", "annonce", "mainos", "hirdet\u00e9s",
    "\u0440\u0435\u043a\u043b\u0430\u043c\u0430", "\u5e83\u544a", "\uad11\uace0", "\u5e7f\u544a"))
_PLAIN = frozenset(("div", "p", "section", "aside", "center", "span", "small", "strong", "em", "b", "i", "ins"))
_ROWS = frozenset(("tr", "td", "th", "caption", *_GROUPS))
_AS_IT_IS = frozenset(("table", "pre", "listing", "blockquote"))        # nothing is a repetition in here
_CARDS = frozenset(("li", "article", "div", "section", "a", "figure"))  # the shapes of a teaser

# a part of an address, or the beginning of one: in /blog/our-open-thread-about-giving it is a word of the title
_TALK_URL = re.compile(r"(?:^|[./])(?:forums?|discuss(?:ions?)?|boards|threads?|showthread|viewtopic)(?=$|[./_-])", re.I)
_TYPES = re.compile(r'"@type"\s*:\s*("[^"]{1,100}"|\[[^\[\]]{1,500}\])')
_ONE_THING = re.compile(r"\w*Article|BlogPosting|Recipe")


def what_it_is(root: Node, url: str) -> tuple:
    """(is a page a conversation, such as a thread of a forum; is it about one thing, such as an article or a
    product), as its address and its metadata say."""
    talk, one, types = bool(_TALK_URL.search(url.split("://", 1)[-1].partition("?")[0])), False, Counter()
    for n in root.iter():
        if n.tag == "meta":
            if (n.attrs.get("property") or n.attrs.get("name") or "").lower() == "og:type":
                one = one or n.attrs.get("content", "").strip().lower() in ("article", "product", "product.item", "og:product")
        elif "itemtype" in n.attrs:
            types.update(re.findall(r"\w+", n.attrs["itemtype"]))
        elif n.tag == "script" and n.attrs.get("type", "").lower() == "application/ld+json":
            for said in _TYPES.findall(n.text()):
                types.update(re.findall(r"\w+", said))
    if types["QAPage"]:
        talk = False                            # there the comments stand under the answers
    elif types["DiscussionForumPosting"]:
        talk = True
    one = one or types["Product"] == 1 or any(map(_ONE_THING.fullmatch, types))
    return talk, one and not talk


class Size:
    """What there is to read in an element: characters of text, of links, of running text, of words outside of links to
    places on this page; how many h1 and how many such links. weight: what all of it is worth."""
    __slots__ = ("chars", "links", "running", "other", "h1", "jumps", "weight", "_open")

    def __init__(self):
        self.chars = self.links = self.running = self.other = self.h1 = self.jumps = self.weight = self._open = 0


_NOTHING = Size()


def measure(root: Node, but=NOT_TEXT) -> dict:
    """id(element) -> its Size, in one pass, so that checking every element stays linear on any page. What stands in
    the elements named in `but` counts for nothing."""
    sizes, order, stack = {}, [], [root]
    while stack:
        n = stack.pop()
        order.append(n)
        stack.extend([c for c in n.children if isinstance(c, Node) and c.tag not in but])
    for n in reversed(order):                   # an element after all that stand in it
        s = sizes[id(n)] = Size()
        if not len(sizes) % 5000:
            pause()
        s.h1 = int(n.tag == "h1")
        link, own_line = n.tag == "a", n.tag in _OWN_LINE
        for c in n.children:
            if isinstance(c, str):
                k = len(c.strip())
                s.chars += k
                if link:
                    s.links += k
                else:
                    s._open += k
                if k > 5 or k and any(map(str.isalpha, c)):         # not "1." or "|"
                    s.other += k
                continue
            t = sizes.get(id(c))
            if t is None:
                continue
            s.chars += t.chars
            s.links += t.chars if link else t.links
            s.running += t.running
            s.other += t.other
            s.h1 += t.h1
            s.jumps += t.jumps
            if c.tag in _OWN_LINE:
                if own_line and s._open >= _RUNNING:
                    s.running += s._open        # the text before a block is a run of its own
                    s._open = 0
            elif not link:
                s._open += t._open
        if own_line:
            if s._open >= _RUNNING:
                s.running += s._open
            s._open = 0
        if link:
            s._open = 0
            if n.attrs.get("href", "").startswith("#"):
                s.jumps, s.other = 1, 0
        s.weight = s.chars - 0.75 * s.links + 2 * s.running
    return sizes


class WholePage:
    """All that a page says, its menus, comments and reviews too: for those who ask for it instead of its content."""

    def __init__(self, root: Node):
        self.element = root.find(lambda n: n.tag == "body") or root
        self.gone = {}


class Main:
    """The content of a page. alone: `root` is a part that was chosen before; only sort out what stands in it."""

    def __init__(self, root: Node, url: str = "", alone: bool = False):
        self.gone = {}                          # id(element) -> why it is left out
        self._tables = {}                       # id(table) -> is it one of data?
        self.sizes = measure(root)
        self.talk, self.one = (False, False) if alone else what_it_is(root, url)
        self.body = self.element = root if alone else next((n for n in self._shown(root) if n.tag == "body"), root)
        pause()
        self._judge()
        if alone:
            return
        if self.net[id(self.body)] < _LITTLE:
            self._without_scripts()
        self._take_back()
        pause()
        self.element = self._choose()
        for step in (self._trim, self._repeats, self._menus):
            pause()
            step()

    def _size(self, n) -> Size:
        return self.sizes.get(id(n), _NOTHING)

    def _shown(self, top):
        """An element and those inside it, in the order of the page, without what is left out or is no text."""
        stack = [top]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(c for c in reversed(n.children)
                         if isinstance(c, Node) and c.tag not in NOT_TEXT and id(c) not in self.gone)

    # --- furniture by tag, role and name

    def _judge(self) -> None:
        """Mark what is furniture, wherever it stands. A block that holds the page itself is none, and a name is none of
        furniture where all blocks of that name together hold the page. "Widget" says least, since site builders call
        everything so: it is asked last, and weighed against what is left of the page."""
        page = self._size(self.body)

        def holds(weight, running, talk) -> bool:       # comments do only if there is not enough beside them
            return weight * 2 > page.weight and not (talk and page.running - running >= _ENOUGH)

        around, quotes, shares = set(), set(), set()        # what stands around <main> can be no furniture
        for n in self.body.iter():
            if n.tag == "main" or n.attrs.get("role") == "main":
                _and_around(n, around)
            elif n.tag == "a":
                if _SHARE_HREF.search(n.attrs.get("href", "")):
                    _and_around(n, shares)
            elif n.tag == "blockquote" and self._size(n).links * 2 < self._size(n).chars:
                _and_around(n, quotes)          # nor a post that the article shows: more than a link to it
        self.large = []                         # (element, is it said by its tag or role): left out, although it holds the page
        named, stack, seen = {}, [c for c in self.body.children if isinstance(c, Node)], 0
        while stack:
            n = stack.pop()
            seen += 1
            if not seen % 5000:
                pause()
            if n.tag in NOT_TEXT:
                continue
            s, (names, linky) = self._size(n), _names(n)
            if self.talk:
                names -= _TALK
            if id(n) in quotes:
                names -= {"social", "widget", "widgets"}
            if n.tag in _ROWS and names and self.of_data(n):
                names &= _TOKENS                # "promo" over a column of prices
            header = n.tag == "header" and not inside(n, ("article", "main"))
            if holds(s.weight, s.running, names & _TALK) or s.h1 and s.weight * 5 > page.weight:
                sure = n.tag in _NEVER_TAGS or header and not s.h1
                if (sure or names & _NEVER) and id(n) not in around:
                    self.gone[id(n)] = n.tag if sure else min(names & _NEVER)
                    self.large.append((n, sure or bool(names & _ROLES & {(n.attrs.get("role") or "").strip().lower()})))
            elif n.tag in DROP or header:
                self.gone[id(n)] = n.tag
                continue
            elif 1 < s.chars <= 16 and self._over_an_ad(n):
                self.gone[id(n)] = "ad"
                continue
            elif not s.h1:
                if s.chars <= _BYLINE:
                    names.discard("author")
                for name in names:
                    named.setdefault(name, []).append(n)
                if linky and s.links * 2 >= s.chars or s.chars <= _SHARE_MAX_TEXT and _share_block(n, shares):
                    self.gone[id(n)] = "links"
                    continue
            stack.extend(c for c in n.children if isinstance(c, Node))
        blocks = named.pop("widget", []) + named.pop("widgets", [])
        for name, those in named.items():
            outer = [self._size(n) for n in _outermost(those)]
            if not holds(sum([s.weight for s in outer]), sum([s.running for s in outer]), name in _TALK):
                for n in those:
                    self.gone.setdefault(id(n), name)
        self._count()
        blocks = [n for n in _outermost(blocks) if id(n) in self.net]
        if sum([self.net[id(n)] for n in blocks]) * 2 <= self.net[id(self.body)]:
            for n in blocks:
                self._leave_out(n, "widget")

    def _over_an_ad(self, n) -> bool:
        """"Advertisement" in a line of its own, and not as a heading, an item, a cell or a link."""
        if len(n.children) != 1 or not isinstance(n.children[0], str) or n.children[0].strip().lower() not in _AN_AD:
            return False
        chars = self._size(n).chars
        while n.tag in _PLAIN and n.parent is not None and self._size(n.parent).chars == chars:
            n = n.parent
        return n.tag in _PLAIN and n.tag in _OWN_LINE

    def of_data(self, n) -> bool:
        """Is a table, or the one that a row or a cell stands in, no frame for the parts of a page: does it have
        headings, or several rows of cells?"""
        while n is not None and n.tag != "table":
            n = n.parent
        if n is not None and id(n) not in self._tables:
            rows = [_parts(row, ("td", "th")) for part in _parts(n, _GROUPS) for row in _parts(part, ("tr",))]
            self._tables[id(n)] = (any(c.tag == "th" for cells in rows for c in cells)
                                   or sum(len(cells) > 1 for cells in rows) > 3)
        return n is not None and self._tables[id(n)]

    def _count(self) -> None:
        """self.net, self.running: id(element) -> its weight and its running text, without what is left out."""
        self.net, self.running = net, running = {}, {}
        sizes, gone, order, stack = self.sizes, self.gone, [], [self.body]
        while stack:
            n = stack.pop()
            kids = [c for c in n.children if isinstance(c, Node) and c.tag not in NOT_TEXT]
            order.append((n, kids))
            stack.extend([c for c in kids if id(c) not in gone])
        for n, kids in reversed(order):
            s = sizes[id(n)]
            weight, run = s.weight, s.running
            for c in kids:
                s, key = sizes[id(c)], id(c)
                weight += net.get(key, 0) - s.weight
                run += running.get(key, 0) - s.running
            net[id(n)], running[id(n)] = weight, run
            if not len(net) % 5000:
                pause()

    def _leave_out(self, n, why: str) -> None:
        """One more block, after everything was counted."""
        self.gone[id(n)] = why
        weight, run = self.net[id(n)], self.running[id(n)]
        while n is not None and id(n) in self.net:
            self.net[id(n)] -= weight
            self.running[id(n)] -= run
            n = n.parent

    def _without_scripts(self) -> None:
        """A page that says nothing without its scripts can hold its text in a <noscript>, for readers such as this one."""
        best, most = None, max(_LITTLE, 4 * self.net[id(self.body)])
        for n in self.body.iter():
            if n.tag == "noscript":
                sizes = measure(n)
                if sizes[id(n)].weight > most:
                    best, most = (n, sizes), sizes[id(n)].weight
        if best:
            self.body, sizes = best
            self.sizes.update(sizes)
            self._judge()

    def _take_back(self) -> None:
        """Next to nothing is left to read: what was too long to be furniture is the page after all. A tag or a role
        says more than a name: such a block comes back only to a page that is as good as empty."""
        left, total = self.net[id(self.body)], self._size(self.body).weight
        back = [id(n) for n, sure in self.large if left < (_LITTLE if sure else total / 20)]
        for key in back:
            self.gone.pop(key, None)
        if back:
            self._count()

    # --- the element with the content

    def _choose(self) -> Node:
        def share(n) -> float:                  # of the page
            return self.net.get(id(n), 0) / max(1, self.net[id(self.body)])

        found = [n for n in self._shown(self.body)
                 if (n.tag in ("main", "article") or n.attrs.get("role") == "main") and share(n) > 0]
        for marked in (lambda n: n.tag == "main", lambda n: n.attrs.get("role") == "main"):
            hit = next((n for n in found if marked(n) and share(n) >= _FAIR), None)
            if hit is not None:
                return hit
        tops = [n for n in found if n.tag == "article" and not inside(n, ("article",))]
        if not tops:
            return self.body
        # The one with the title of the page is the article, the others are teasers. Without a title it is one that
        # is longer than the rest; else they are the items of a list, and the page if they hold more than half of it.
        titled = [n for n in tops if self._size(n).h1 and self.running.get(id(n), 0) >= _REPEATED]
        if len(titled) == 1 and self._size(titled[0]).h1 == self._size(self.body).h1:
            return titled[0]
        longest = max(tops, key=share)
        if share(longest) >= 0.6 * sum(map(share, tops)):
            return longest if share(longest) >= _FAIR else self.body
        items = _common(tops)
        return items if share(items) > 0.5 else self.body

    # --- what else is in it, and is not the page

    def _trim(self) -> None:
        """What stands behind the element that holds nearly all running text is something else: other articles, the
        author, a newsletter. So are teasers of other pages before it, where a page says that it is about one thing.
        What looks like the body itself, such as the next section of a manual, stays."""
        own, cards = self._teasers() if self.one else (self.running, {})
        whole, n = own.get(id(self.element), 0), self.element
        while whole >= _BODY:
            kids = [c for c in n.children if isinstance(c, Node)]
            at = next((i for i, c in enumerate(kids) if own.get(id(c), 0) >= _CORE * whole), None)
            if at is None or not any(isinstance(c, Node) and c.tag in _HOLDS for c in kids[at].children):
                break                           # what stands behind a long paragraph is the next one
            if kids[at].tag == "li" or kids[at].tag in _ROWS and self.of_data(kids[at]):
                break                           # nor does a long item end a list, or a long row a table
            alike = (kids[at].tag, kids[at].attrs.get("class", ""))
            for i, c in enumerate(kids):
                if i == at or c.tag in NOT_TEXT or self._size(c).h1:
                    continue
                if i < at:
                    if cards.get(id(c), 0) * 2 >= max(1, self._size(c).chars):
                        self.gone.setdefault(id(c), "before")
                elif self.one or (c.tag, c.attrs.get("class", "")) != alike:
                    self.gone.setdefault(id(c), "behind")
            n = kids[at]

    def _teasers(self) -> tuple:
        """(id(element) -> its running text without the teasers of other pages, id(element) -> characters in such
        teasers). A teaser is an item of a list, short and with a link for a title."""
        own, cards, stack = {}, {}, [(self.element, False)]
        while stack:
            n, done = stack.pop()
            if n is not self.element and (n.tag in NOT_TEXT or id(n) in self.gone):
                continue
            kids = [c for c in n.children if isinstance(c, Node)]
            if not done:
                stack.append((n, True))
                stack.extend((c, False) for c in kids)
                continue
            kids = [c for c in kids if id(c) in own]
            teasers = {id(c) for c in kids if self._is_teaser(c)}
            if len(teasers) < 3:
                teasers = set()
            own[id(n)] = self.running[id(n)] - sum(self.running[id(c)] for c in kids) + sum(
                own[id(c)] for c in kids if id(c) not in teasers)
            cards[id(n)] = sum(self._size(c).chars if id(c) in teasers else cards[id(c)] for c in kids)
        return own, cards

    def _is_teaser(self, n) -> bool:
        s = self._size(n)
        if n.tag not in _CARDS or not 15 <= s.chars <= 700 or s.links < 15:
            return False
        stack, steps = [(n, False)], 0
        while stack and steps < 100:            # does its first text stand in a link?
            steps += 1
            c, linked = stack.pop()
            if isinstance(c, str):
                if any(map(str.isalnum, c)):
                    return linked
            elif c.tag not in NOT_TEXT and id(c) not in self.gone:
                linked = linked or c.tag == "a" and not c.attrs.get("href", "#").startswith("#")
                stack.extend((k, linked) for k in reversed(c.children))
        return False

    def _repeats(self) -> None:
        """A page made for two kinds of screens says the same twice, and a slider repeats its slides: the second time
        is left out. One paragraph is a copy only when the same stands before it: two products can have the same
        ingredients, two events the same description."""
        said, whole, order, stack = {}, set(), [], [self.element]   # id(element) -> a number for its text; those of several parts
        while stack:
            n = stack.pop()
            order.append(n)
            stack.extend([c for c in n.children if isinstance(c, Node) and c.tag not in NOT_TEXT and id(c) not in self.gone])
        for n in reversed(order):
            parts = [" ".join(c.split()) if isinstance(c, str) else said.get(id(c)) for c in n.children]
            blocks = [isinstance(c, Node) and (c.tag in _OWN_LINE or id(c) in whole) for c, p in zip(n.children, parts) if p]
            parts = [p for p in parts if p]
            said[id(n)] = parts[0] if len(parts) == 1 else hash(tuple(parts)) if parts else None
            if any(blocks) and (len(blocks) > 1 or any([id(c) in whole for c in n.children])):
                whole.add(id(n))
        first, stack = set(), [(self.element, None, None)]
        while stack:
            n, outer, before = stack.pop()
            text = said[id(n)]
            if text != outer and self.running[id(n)] >= _REPEATED and (n.tag in _OWN_LINE or id(n) in whole):
                if (text if id(n) in whole else (before, text)) in first:
                    if n.tag != "li":           # two lists can have a step in common
                        self.gone[id(n)] = "again"
                    continue
                first.update((text, (before, text)))
            inside = []
            for c in n.children:
                if isinstance(c, str):
                    before = " ".join(c.split()) or before
                elif said.get(id(c)):
                    if c.tag not in _AS_IT_IS:
                        inside.append((c, text, before))
                    before = said[id(c)]
            stack.extend(reversed(inside))

    def _menus(self) -> None:
        """Lists of links without a name: a table of contents that only says the headings again and, on a page without
        <main> and <article>, bare menus."""
        titles, levels, bare, below = None, {}, self.element is self.body, None
        stack = [(self.element, True, "")]      # an element, can it be a table of contents, the tag of what comes after it
        while stack:                            # from the end of the page to its beginning
            n, ask, then = stack.pop()
            if isinstance(n, str):
                below = None
                continue
            if n is not self.element:
                s = self._size(n)
                if below is not None and s.chars:       # "In this article" right above one that was left out goes as well
                    label = s.chars <= _LABEL and n.tag != "h1" and (n.tag not in HEADINGS or below in HEADINGS)
                    below = None
                    if label and not n.text(most=2 * _LABEL).rstrip().endswith((".", "!")):
                        self.gone[id(n)] = "contents"
                        continue
                if ask and s.jumps > 3 and s.chars and not s.other:
                    if titles is None:
                        titles = {_title_key(h.text()): h.tag for h in self._shown(self.element) if h.tag in HEADINGS}
                        levels = Counter(titles.values())
                    if _says_the_titles(n, titles, levels):
                        self.gone[id(n)], below = "contents", then
                        continue
                    ask = False                 # then nothing inside it is one: no element is looked at twice
                if bare and _bare_link_list(n):
                    self.gone[id(n)] = "links"
                    continue
            kids = []
            for c in reversed(n.children):
                if isinstance(c, str):
                    if c.strip():
                        kids.append((c, False, ""))
                        then = ""
                elif c.tag not in NOT_TEXT and id(c) not in self.gone:
                    kids.append((c, ask, then))
                    then = c.tag if self._size(c).chars else then
            stack.extend(reversed(kids))


# --- single elements -------------------------------------------------------------------

def _and_around(n: Node, around: set) -> None:
    """An element and all that hold it."""
    while n is not None and id(n) not in around:
        around.add(id(n))
        n = n.parent


def _names(n: Node) -> tuple:
    """(the names of furniture in an element's role, class and id, those that count only for a block of links)"""
    a = n.attrs
    if not ("class" in a or "id" in a or "role" in a):
        return set(), set()
    names, linky = {(a.get("role") or "").strip().lower()} & _ROLES, set()
    for tok in f"{a.get('class', '')[:MAX_NAMES]} {a.get('id', '')[:MAX_NAMES]}".lower().split()[:20]:
        if tok in _TOKENS:
            names.add(tok)
            continue
        parts = [p for p in _NAME_SPLIT.split(tok) if p]
        if parts:
            ends = {parts[0], parts[-1]}
            names |= ends & _NAMES
            linky |= ends & _LINKY
    return names, linky


# share bars: links that only post the page somewhere else, and Cloudflare's obfuscated
# e-mail links (cdn-cgi/l/email-protection), which carry an encoded address
_SHARE_HREF = re.compile(
    r"facebook\.com/(sharer|share\.php|dialog/share)|twitter\.com/(intent|share)|x\.com/intent|"
    r"linkedin\.com/(sharing|shareArticle|cws/share)|pinterest\.[a-z.]+/pin/create|"
    r"reddit\.com/submit|wa\.me/\?|api\.whatsapp\.com/send|whatsapp://send|t\.me/share|"
    r"telegram\.me/share|bsky\.app/intent|threads\.net/intent|mailto:\?|"
    r"/cdn-cgi/l/email-protection", re.I)
_SHARE_LABEL = re.compile(r"(^|[\s_-])(share|sharing|sharebar|share-bar|social-share|"
                          r"share-tools|share-buttons|article-share|post-share)([\s_-]|$)", re.I)
_SHARE_NAMED = ("class", "id", "aria-label", "role", "data-component")
_SHARE_TAGS = {"div", "ul", "ol", "section", "span", "p", "aside", "figure", "li", "menu"}
_SHARE_MAX_TEXT = 300
_SHARE_MAX_NODES = 200


def _share_block(n: Node, shares: set) -> bool:
    """A short element that is a share bar: labelled as one, or made of share links (shares: the ids of all that hold
    one). The walk is bounded, so checking every element of a deeply nested page stays linear, not quadratic."""
    if n.tag not in _SHARE_TAGS:
        return False
    label = " ".join([n.attrs[k] for k in _SHARE_NAMED if k in n.attrs]) if n.attrs else ""
    labelled = "shar" in label.lower() and _SHARE_LABEL.search(label) is not None
    if not labelled and id(n) not in shares:
        return False
    links, button, nodes, stack = [], False, 0, [n]
    while stack:
        cur = stack.pop()
        nodes += 1
        if nodes > _SHARE_MAX_NODES:
            return False
        if cur.tag == "a" and cur.attrs.get("href"):
            links.append(cur.attrs["href"])
        elif cur.tag == "button":
            button = True
        stack.extend(c for c in cur.children if isinstance(c, Node))
    if not links and not button:
        return False
    if labelled:
        return True
    shares = sum(1 for h in links if _SHARE_HREF.search(h))
    return shares >= 2 and shares * 2 >= len(links)


def _bare_link_list(n: Node) -> bool:
    """A ul/ol of four or more items, each nothing but one link: a menu written without a name."""
    if n.tag not in ("ul", "ol"):
        return False
    items = [c for c in n.children if isinstance(c, Node)]
    if len(items) < 4:
        return False
    for li in items:
        kids = [c for c in li.children if isinstance(c, Node) or c.strip()]
        if li.tag != "li" or len(kids) != 1 or not isinstance(kids[0], Node) or kids[0].tag != "a":
            return False
        if kids[0].find(lambda x: x.tag == "img") is not None:
            return False
    return True


def _parts(n: Node, tags) -> list:
    return [c for c in n.children if isinstance(c, Node) and c.tag in tags]


def _title_key(text: str) -> str:
    """The words of a title in lower case, without a number before them."""
    words = re.findall(r"\w+", text.lower())
    first = next((i for i, w in enumerate(words) if not w.isdigit()), 0)
    return " ".join(words[first:])


def _says_the_titles(n: Node, titles: dict, levels: dict) -> bool:
    """Does a block that is made of links to places on this page only say again what its headings say? Three
    in four of the links are named like one, and two in three of the headings of some level are there.
    titles: name -> tag; levels: tag -> how many."""
    links = {_title_key(a.text()) for a in n.iter() if a.tag == "a"}
    named = [t for t in links if t in titles]
    return len(named) * 4 >= len(links) * 3 and any(
        k > 2 and k * 3 >= levels[tag] * 2 for tag, k in Counter(titles[t] for t in named).items())


def _outermost(nodes: list) -> list:
    """Those that stand in none of the others."""
    known, out = {id(n): True for n in nodes}, []       # id(element) -> is it one of them, or in one of them
    for n in nodes:
        way, p = [], n.parent
        while p is not None and id(p) not in known:     # no element is asked twice
            way.append(id(p))
            p = p.parent
        within = p is not None and known[id(p)]
        known.update(dict.fromkeys(way, within))
        if not within:
            out.append(n)
    return out


def inside(n: Node, tags) -> bool:
    p = n.parent
    while p is not None and p.tag not in tags:
        p = p.parent
    return p is not None


def _common(nodes: list) -> Node:
    """The innermost element that holds them all."""
    way, n = [], nodes[0]
    while n is not None:
        way.append(n)
        n = n.parent
    places, common = {id(n): i for i, n in enumerate(way)}, 0
    for n in nodes:
        while id(n) not in places:
            n = n.parent
        common = max(common, places[id(n)])
    return way[common]
