"""tree.py and visible.py against a real browser: broken pages made at random, read here and by Chrome."""
import html
import json
import random
import re

import pytest
from test_tree import IMPLIED, SHAPES, shape, tree

from ww_scraper.extract import parse_html
from ww_scraper.render import find_browser, render_page
from ww_scraper.tree import _TreeBuilder

pytestmark = pytest.mark.skipif(find_browser() is None, reason="no Chrome or Chromium")

# <search> is left out: browsers do not agree about it yet
POOLS = [
    "div p section article ul ol li dl dt dd blockquote h1 h2 h3 pre center address figure nav aside menu dir listing details dialog".split(),
    "span b i a em strong code small u font label sub nobr tt big s a font b i".split(),
    "table tr td th tbody thead tfoot caption col colgroup".split(),
    "form button select option optgroup input textarea hr br img legend".split(),
    "svg math g mi mo mtext mglyph foreignObject desc title annotation-xml semantics path font p table".split(),
    "object marquee applet template iframe xmp script style title video audio canvas datalist".split(),
    "ruby rb rt rtc rp html body head base link meta custom-tag bloc\u212aquote area wbr embed param".split(),
]
ATTRIBUTES = ["", "", "", "", " id=q", " color=red", " encoding=text/html", " a='>'", ' b="x y"', " / c", " type=hidden"]
PIECES = ["<!-- x -->", "<!-->", "<!--->", "<!-- a --!>", "<![CDATA[ y ]]>", "</>", "</ x>", "<?php z ?>", "<!x>", "< ", "&amp;", "\0",
          "<!-- <script> ", "-->", "<script><!--<script></script>", "</script>", "<plaintext>", "<frameset>"]
STYLES = ["display:none"] * 5 + ["visibility:hidden"] * 2 + ["visibility:visible"] * 2 + ["font-size:0"] * 2 + ["font-size:14px", "color:red"]
OLD = '<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">'


def broken_page(rnd, n, attribute) -> str:
    """A page with the texts T<n>x0, T<n>x1, ..."""
    pool = POOLS[0] * 2 + POOLS[1] * 2 + [t for extra in POOLS[2:] for t in extra * rnd.choice((0, 0, 0, 1, 2))]
    out, opened, k = [rnd.choice(["<!doctype html>"] * 5 + ["", OLD])], [], 0
    for _ in range(rnd.randint(4, 30)):
        r = rnd.random()
        if r < .38:
            opened.append(rnd.choice(pool))
            out.append(f"<{opened[-1]}{attribute(rnd)}{'/' if rnd.random() < .06 else ''}>")
        elif r < .66 and opened:
            out.append(f"</{rnd.choice(opened[-4:]) if rnd.random() < .85 else rnd.choice(pool)}>")
        elif r < .7:
            out.append(rnd.choice(PIECES if rnd.random() < .2 else PIECES[:-2]))
        else:
            out.append(f"T{n}x{k}{rnd.choice(('', ' '))}")
            k += 1
    return "".join(out)


def ask_chrome(site, docs, script):
    """What `script` makes of the list `docs` in the browser."""
    data = json.dumps(docs).replace("<", "\\u003c")
    site.signals["/signals/docs"] = (f"<!doctype html><meta charset=utf-8><body><script type=application/json id=docs>{data}</script><script>"
                                     f"const docs = JSON.parse(document.getElementById('docs').textContent); const out = (() => {{{script}}})();"
                                     "document.body.innerHTML = '<pre id=out></pre>';"
                                     "document.getElementById('out').textContent = JSON.stringify(out);</script>", None, None)
    dom = render_page(site.base + "/signals/docs", allow_loopback=True, wait_ms=300, max_bytes=50_000_000).html
    return json.loads(html.unescape(re.search(r'<pre id="out">(.*?)</pre>', dom, re.S).group(1)))


def test_chrome_builds_the_same_shapes(site):
    script = """
      const flat = %s, f = document.createElement('iframe'); document.body.append(f);
      const shape = top => { const out = [];
        const walk = n => { for (const c of (n.localName == 'template' && n.content || n).childNodes) {
          if (c.nodeType == 3 || c.nodeType == 4) typeof out.at(-1) == 'object' ? out.at(-1).push(c.data) : out.push([c.data]);
          else if (c.nodeType == 1) flat.includes(c.localName) ? walk(c) : out.push(c.localName.replace(/[A-Z]/g, x => x.toLowerCase()) + `(${shape(c)})`); } };
        walk(top); return out.map(x => typeof x == 'object' ? x.join('').trim() : x).filter(Boolean).join(' ') };
      return docs.map(src => { const d = f.contentDocument; d.open(); d.write(src); d.close(); return shape(d) });""" % json.dumps(IMPLIED)
    docs = ["<!doctype html>" + source for source in SHAPES]
    assert dict(zip(SHAPES, ask_chrome(site, docs, script))) == SHAPES
    assert [shape(tree(d)) for d in docs] == list(SHAPES.values())


def test_every_text_stands_in_the_same_elements(site):
    rnd = random.Random(2)
    docs = [broken_page(rnd, n, lambda r: r.choice(ATTRIBUTES)) for n in range(4000)]
    chrome = ask_chrome(site, docs, r"""
      const out = {}, walk = (n, path) => { for (const c of n.childNodes) {
        if (c.nodeType == 3 || c.nodeType == 4) for (const t of c.data.match(/T\d+x\d+/g) || []) out[t] = path;
        else if (c.nodeType == 1) walk(c.localName == 'template' && c.content || c, [...path, c.localName.replace(/[A-Z]/g, x => x.toLowerCase())]) } };
      for (const src of docs) walk(new DOMParser().parseFromString(src, 'text/html'), []);
      return out;""")
    ours = {}
    for source in docs:
        b = _TreeBuilder()
        b.is_raw = lambda tag, b=b: tag != "noscript" and _TreeBuilder.is_raw(b, tag)       # as a DOMParser reads
        b.parse(source)
        stack = [(b.root, [])]
        while stack:
            n, path = stack.pop()
            for c in n.children:
                if isinstance(c, str):
                    ours.update(dict.fromkeys(re.findall(r"T\d+x\d+", c), path))
                else:
                    stack.append((c, path + [c.tag]))

    def inside(path):
        return [t for t in path if t not in ("html", "head", "body")]
    texts = re.findall(r"T\d+x\d+", "".join(docs))
    pairs = [(t, inside(chrome.get(t, ["gone"])), inside(ours.get(t, ["gone"]))) for t in texts]
    # where in a template a text stands does not matter: nobody sees it
    other = [p for p in pairs if p[1] != p[2] and not ("template" in p[1] and "template" in p[2])]
    assert len(texts) > 15_000 and len(other) <= len(texts) // 5000, other


def test_formulas_show_what_chrome_draws(site):
    rnd = random.Random(4)
    tags = ("mrow mi mo mn mtext ms semantics maction annotation annotation-xml mphantom merror mstyle msup msub msubsup munder mover munderover "
            "mfrac msqrt mroot mtable mtr mtd mpadded foo b span p svg tr td table caption math").split()
    docs = []
    for n in range(3000):
        out, opened, k = ["<math>"], [], 0
        for _ in range(rnd.randint(3, 18)):
            r = rnd.random()
            if r < .45:
                opened.append(rnd.choice(tags))
                out.append(f"<{opened[-1]}{rnd.choice(['', '', '', '', ' style=display:none', ' encoding=text/html'])}>")
            elif r < .7 and opened:
                out.append(f"</{opened.pop()}>")
            else:
                out.append(f"T{n}x{k} ")
                k += 1
        docs.append("".join(out + [f"</{t}>" for t in reversed(opened)] + ["</math>"]))
    drawn = ask_chrome(site, docs, r"""
      const out = [];
      for (const src of docs) {
        const d = document.createElement('div'); d.innerHTML = src; document.body.append(d);
        const it = document.createTreeWalker(d, NodeFilter.SHOW_TEXT), r = document.createRange();
        while (it.nextNode()) {
          r.selectNodeContents(it.currentNode);
          if (r.getClientRects().length && getComputedStyle(it.currentNode.parentElement).visibility == 'visible')
            out.push(...it.currentNode.data.match(/T\d+x\d+/g) || []);
        }
        d.remove();
      }
      return out;""")
    shown = [t for source in docs for t in re.findall(r"T\d+x\d+", parse_html(source, "https://a.test/", hidden=True).markdown)]
    assert len(shown) == len(set(shown)) > 2000 and set(shown) <= set(drawn)
    assert len(set(drawn) - set(shown)) < len(drawn) / 25          # notes, and elements of a formula named like others


def test_no_text_that_chrome_hides_is_shown(site):
    rnd = random.Random(3)

    def attribute(r):
        return f' style="{r.choice(STYLES)}"' if r.random() < .45 else ""
    docs = [d for d in (broken_page(rnd, n, attribute) for n in range(4000))
            if not re.search(r"<(body|html) style|<rp|<datalist|<plaintext|<frameset", d)]       # shown on purpose, or never
    chrome = ask_chrome(site, docs, r"""
      const out = {}, f = document.createElement('iframe'); document.body.append(f);
      for (const src of docs) {
        const d = f.contentDocument, w = f.contentWindow; d.open(); d.write(src); d.close();
        const it = d.createTreeWalker(d, NodeFilter.SHOW_TEXT);
        while (it.nextNode()) {
          const e = it.currentNode.parentElement, s = e && w.getComputedStyle(e); let hidden = !e || s.visibility != 'visible' || parseFloat(s.fontSize) < 2;
          for (let a = e; a; a = a.parentElement) hidden ||= w.getComputedStyle(a).display == 'none';
          for (const t of it.currentNode.data.match(/T\d+x\d+/g) || []) out[t] = hidden;
        }
      }
      return out;""")
    shown, apart = set(), set()
    for source in docs:
        p = parse_html(source, "https://a.test/", hidden=True)
        shown.update(re.findall(r"T\d+x\d+", p.markdown))
        apart.update(re.findall(r"T\d+x\d+", p.hidden_text))
    hidden = {t for t in re.findall(r"T\d+x\d+", "".join(docs)) if chrome.get(t, True)}
    assert len(hidden) > 4000 and sorted(shown & hidden) == []
    assert len(apart) > 3000 and sorted(apart - hidden) == []
