"""Generated article pages whose main text is known, in the layouts real sites use.

Every page carries one article: a title (h1) and 6 to 12 paragraphs drawn from CONTENT_WORDS.
Around it sit the blocks a reader skips: menus, sidebars with widgets, cookie banners,
newsletter boxes, comment threads, related posts, breadcrumbs. Their text is drawn from
BOILER_WORDS, a vocabulary that shares no word with CONTENT_WORDS, so every output word can
be told apart: a content word is recall, a boilerplate word is noise.

Layouts:

  semantic        header/nav/main/article/aside/footer, the control
  div-layout      no semantic tags: div#header with ul.menu, div#content, div#sidebar
                  with widgets, div#footer
  div-banners     div-layout plus a cookie consent bar and a newsletter box in the body
  main-sidebar    <main> that holds both the article column and a div.sidebar
  comments        <main><article> followed by div#comments with a reply form text
  related         <article> that ends with a div.related-posts block
  breadcrumbs     <main> with an ol.breadcrumb above the title
  aria-roles      divs marked role=navigation / complementary / contentinfo / banner
  grid-unnamed    a CSS-grid page whose blocks carry no telling name: div.top with a list
                  of links, div.col-8 with the article, div.col-4 with link lists, div.bottom
"""
from __future__ import annotations

import random

CONTENT_WORDS = (
    "river harbour lantern orchard granite meadow copper falcon willow canyon tide ember "
    "glacier saffron compass marble thistle cedar beacon quarry pebble lagoon timber "
    "violet basalt heron juniper prairie ridge cobalt fjord mosaic tundra amber delta "
    "summit orchid walnut spruce garnet maple osprey quartz kelp dune bramble cypress "
    "lichen ochre plateau rapids sorrel tamarind umber vesper yarrow zephyr alder birch "
    "clover dahlia fennel ginger hazel iris jasmine kestrel lilac myrtle nutmeg olive "
    "poppy quince rowan sage tansy urchin verbena wren yucca acorn bison crane drake "
    "egret finch gecko hare ibis jackal koala lemur marten newt otter puffin quail raven "
    "stoat toucan viper walrus yak zebu anchor barge cutter dinghy ferry galley hull "
    "jetty keel mast oar pier quay rudder sail tiller wharf").split()

BOILER_WORDS = (
    "accept cookies consent privacy settings subscribe newsletter inbox login register "
    "account cart checkout home blog about contact shop careers press sitemap terms "
    "policy copyright rights reserved follow share tweet like comment reply reviewer "
    "posted ago trending popular archives categories tags widget advertisement sponsored "
    "partner offer discount deal signup email address submit search menu toggle close "
    "dismiss notification preferences manage vendors analytics marketing essential "
    "functional storage partners recommended related readers stories next previous").split()

assert not set(CONTENT_WORDS) & set(BOILER_WORDS)


def _sentence(rng, words, n):
    return " ".join(rng.choice(words) for _ in range(n)).capitalize() + "."


def _para(rng, words, sentences=(3, 6), length=(8, 18)):
    return " ".join(_sentence(rng, words, rng.randint(*length)) for _ in range(rng.randint(*sentences)))


def _links(rng, n, cls=None):
    c = f' class="{cls}"' if cls else ""
    items = "".join(f'<li><a href="/{w}">{w.capitalize()}</a></li>'
                    for w in rng.sample(BOILER_WORDS, n))
    return f"<ul{c}>{items}</ul>"


def _article(rng):
    title = " ".join(rng.choice(CONTENT_WORDS) for _ in range(rng.randint(4, 8))).capitalize()
    paras = [_para(rng, CONTENT_WORDS) for _ in range(rng.randint(6, 12))]
    body = f"<h1>{title}</h1>" + "".join(f"<p>{p}</p>" for p in paras)
    gold = " ".join([title] + paras)
    return body, gold


def _widgets(rng):
    return "".join(f'<div class="widget"><h3>{rng.choice(BOILER_WORDS).capitalize()}</h3>'
                   f'{_links(rng, 5)}</div>' for _ in range(3))


def _cookie(rng):
    return (f'<div id="cookie-consent" class="cookie-banner"><p>{_para(rng, BOILER_WORDS, (2, 3))}'
            f'</p><span>Accept</span> <span>Manage preferences</span></div>')


def _newsletter(rng):
    return f'<div class="newsletter-signup"><h2>Newsletter</h2><p>{_para(rng, BOILER_WORDS, (1, 2))}</p></div>'


def _comments(rng):
    items = "".join(f'<li class="comment"><p class="comment-author">Reviewer posted ago</p>'
                    f'<p>{_para(rng, BOILER_WORDS, (1, 3))}</p></li>' for _ in range(rng.randint(3, 6)))
    return (f'<div id="comments" class="comments-area"><h2>Comments</h2><ol class="comment-list">'
            f'{items}</ol><div id="respond"><h3>Leave a reply</h3><p>{_para(rng, BOILER_WORDS, (1, 1))}'
            f'</p></div></div>')


def _related(rng):
    items = "".join(f'<div class="related-item"><h4>{_sentence(rng, BOILER_WORDS, 5)}</h4>'
                    f'<p>{_sentence(rng, BOILER_WORDS, 12)}</p></div>' for _ in range(3))
    return f'<div class="related-posts"><h3>Related stories</h3>{items}</div>'


def page(layout: str, rng: random.Random):
    art, gold = _article(rng)
    menu = _links(rng, 8, "menu")
    if layout == "semantic":
        html = (f"<header><nav>{menu}</nav></header><main><article>{art}</article></main>"
                f"<aside>{_widgets(rng)}</aside><footer><p>{_para(rng, BOILER_WORDS, (1, 2))}</p></footer>")
    elif layout in ("div-layout", "div-banners"):
        extra = _cookie(rng) + _newsletter(rng) if layout == "div-banners" else ""
        html = (f'<div id="header"><div class="logo">Shop</div>{menu}</div>'
                f'<div id="wrapper"><div id="content"><div class="post">{art}</div></div>'
                f'<div id="sidebar">{_widgets(rng)}</div></div>'
                f'<div id="footer"><p>{_para(rng, BOILER_WORDS, (1, 2))}</p></div>{extra}')
    elif layout == "main-sidebar":
        html = (f'<header>{menu}</header><main><div class="content-area">{art}</div>'
                f'<div class="sidebar">{_widgets(rng)}</div></main>')
    elif layout == "comments":
        html = f"<header>{menu}</header><main><article>{art}</article>{_comments(rng)}</main>"
    elif layout == "related":
        html = f"<header>{menu}</header><article>{art}{_related(rng)}</article>"
    elif layout == "breadcrumbs":
        crumbs = ('<ol class="breadcrumb"><li><a href="/">Home</a></li><li><a href="/blog">Blog'
                  '</a></li><li>Stories</li></ol>')
        html = f"<header>{menu}</header><main>{crumbs}{art}</main>"
    elif layout == "aria-roles":
        html = (f'<div role="banner"><div role="navigation">{menu}</div></div>'
                f'<div class="page"><div class="col-main">{art}</div>'
                f'<div class="col-side" role="complementary">{_widgets(rng)}</div></div>'
                f'<div role="contentinfo"><p>{_para(rng, BOILER_WORDS, (1, 2))}</p></div>')
    elif layout == "grid-unnamed":
        html = (f'<div class="top">{_links(rng, 8)}</div><div class="row"><div class="col-8">{art}</div>'
                f'<div class="col-4">{"".join(_links(rng, 6) for _ in range(3))}</div></div>'
                f'<div class="bottom">{_links(rng, 6)}<p>Copyright rights reserved</p></div>')
    else:
        raise ValueError(layout)
    doc = f'<!doctype html><html lang="en"><head><title>T</title></head><body>{html}</body></html>'
    return doc, gold


LAYOUTS = ["semantic", "div-layout", "div-banners", "main-sidebar", "comments", "related",
           "breadcrumbs", "aria-roles", "grid-unnamed"]


def corpus(per_layout: int = 25, seed: int = 2026):
    rng = random.Random(seed)
    for layout in LAYOUTS:
        for i in range(per_layout):
            html, gold = page(layout, rng)
            yield {"layout": layout, "i": i, "html": html, "gold": gold}
