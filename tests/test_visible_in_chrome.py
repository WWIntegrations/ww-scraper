"""visible.py against a real browser: the same random style attributes, read here and by Chrome."""
import html
import random
import re

import pytest

from ww_scraper import visible
from ww_scraper.render import find_browser, render_page
from ww_scraper.tree import build_tree

pytestmark = pytest.mark.skipif(find_browser() is None, reason="no Chrome or Chromium")

VALUES = {
    "display": ["none", "block", "NONE", "flex", "foo", "none none", "block flow", "block block", "n\\6fne", "bloc\u212a", "\u00a0block",
                "no/**/ne", "/**/none", "'none'", "initial", "revert", "(none)", "none!important", "block ! important",
                "none !imp\\6frtant", "foo(1)", "none\\", "contents", "list-item"],
    "visibility": ["hidden", "visible", "collapse", "none", "hidden hidden", "inherit", "revert", "hid\\64 en", "hidden/**/"],
    "font-size": ["0", "0px", "1px", "14px", "0.5em", "2em", ".5px", "0.", "1e1px", "0e3", "-3px", "-0px", "medium", "larger", "99foo",
                  "12PX", "12 px", "0%", "150%", "1vw", "0.01rem", "\u0661px", "1px 2px", "+0px", "1rlh", "1cqw", "xxx-small"],
    "font": ["0/0 a", "14px a", "14px", "bold 14px/2 'A B', serif", "0 a", "caption", "inherit", "italic 0.5px x", "14px 7", "14px a,",
             "small-caps bold 1px/1 \"q\"", "medium a", "14px / 2 a", "14 a", "bold bold 14px a", "10px inherit"],
    "position": ["absolute", "fixed", "relative", "static", "sticky", "foo"],
    "left": ["-9999px", "0", "auto", "-998px", "-200vw", "-1e4px", "-9999px 0"],
    "margin": ["0 0 0 -9999px", "0", "0 auto", "1px 2px 3px 4px 5px"],
    "text-indent": ["-9999px", "0", "2em", "-9999px hanging", "hanging -9999px"],
    "clip": ["rect(0,0,0,0)", "rect(0 0 0 0)", "rect(1px,1px,1px,1px)", "auto", "rect(0,0,0)", "rect(0 0 0 0", "rect(0,0,0,0) x"],
    "clip-path": ["inset(50%)", "none", "inset(0)", "inset( 50% )"],
    "content": ["';display:block;'", "\";display:none;\"", "'a\nb;display:block'", "'\\';display:block'"],
    "x": ["(;display:block", "[;display:none;]", "{;display:block}", ")", "\\;display:block", "'", "/*"],
}
SCRIPT = r"""
const far = v => parseFloat(v) <= -999;
const hidden = e => { const s = getComputedStyle(e);
  return s.display == 'none' || s.visibility != 'visible' || parseFloat(s.fontSize) < 2 || far(s.marginLeft) || far(s.textIndent)
    || !['static', 'sticky'].includes(s.position) && far(s.left) || /^rect\(([01]px(, )?){4}\)$/.test(s.clip) || /^inset\(50%/.test(s.clipPath) };
const out = [...document.querySelectorAll('div')].map(e => hidden(e) ? 1 : 0).join('');
document.body.innerHTML = '<pre id=out>' + out + '</pre>';
"""


def _attributes(count):
    rnd = random.Random(20)
    for _ in range(count):
        parts = []
        for _ in range(rnd.randint(1, 4)):
            name = rnd.choice(("display", "visibility", "font-size", "font", rnd.choice(list(VALUES))))
            written = rnd.choice((name, name, name, name.upper(), f"\\{ord(name[0]):x} {name[1:]}", name[0] + "/**/" + name[1:], name + "/**/"))
            parts.append(written + rnd.choice((":", " : ")) + rnd.choice(VALUES[name]))
        yield rnd.choice((";", " ; ", ";;")).join(parts)


def test_styles_are_settled_as_in_chrome(site):
    attrs = list(_attributes(6000))
    body = "".join(f'<div style="{html.escape(a)}">x</div>' for a in attrs)
    site.signals["/signals/styles"] = (f"<!doctype html><meta charset=utf-8><body>{body}<script>{SCRIPT}</script>", None, None)
    dom = render_page(site.base + "/signals/styles", allow_loopback=True, wait_ms=200, max_bytes=20_000_000).html
    chrome = [c == "1" for c in re.search(r'<pre id="out">(\d+)</pre>', dom).group(1)]
    root = build_tree("<!doctype html><body>" + body)
    boxes = list(root.find(lambda n: n.tag == "body").children)
    taken = {id(n) for n, _, _ in visible.take_hidden(root)[0]}
    ours = [id(n) in taken for n in boxes]
    assert len(chrome) == len(ours) and 1000 < sum(chrome) < 5000
    assert [a for a, c, o in zip(attrs, chrome, ours) if c != o] == []
