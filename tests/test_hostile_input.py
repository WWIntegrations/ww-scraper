"""Input made to be slow: no pattern of the package and no reader of pages may need more than
linear time. A page of a few megabytes would otherwise keep a run busy for hours."""
import ast
import importlib
import os
import pathlib
import pkgutil
import re
import subprocess
import sys
import time

import pytest

import ww_scraper

ROOT = pathlib.Path(ww_scraper.__file__).parent
PIECES = ["a", "1", " ", "\n", "-", ".", "/", "<", '"', "'", "#", "=", "&", "%", "@", ",", ":", ";", "(", ")", "[", "]", "|", "*",
          "_", "+", "`", "~", "\\", "{", "a.", "a-", "a@", "a:", "a,", "a ", " a", "a/", "1.", "1 ", "1,", "1-", "- ", ", ", "<a ",
          'a="', "&a", "https://", "\t", "\r\n", "ą", "![", "](", "<div id=app ", "medium ", "1px ", "a, "]
HEADS = ["", "a", "<a ", "https://"]
ANCHORED = ("_VALID",)          # tables of patterns that are only used with fullmatch


def patterns() -> dict:
    """{(pattern, flags, method): where}: every pattern compiled at the top of a module or used
    inside a function. match and fullmatch look at one place, so they are timed that way."""
    out, searched = {}, set()
    trees = {p: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(ROOT.rglob("*.py"))}
    calls = [(p, n) for p, t in trees.items() for n in ast.walk(t)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    for path, node in calls:
        f = node.func
        name = f.value.id if isinstance(f.value, ast.Name) else f.value.attr if isinstance(f.value, ast.Attribute) else ""
        if f.attr in ("search", "sub", "subn", "finditer", "findall", "split"):
            searched.add(name)
        if name == "re" and f.attr != "compile" and node.args and isinstance(node.args[0], ast.Constant):
            names = {n.attr for a in [*node.args[1:], *(k.value for k in node.keywords)] for n in ast.walk(a)
                     if isinstance(n, ast.Attribute)}
            flags = sum(int(getattr(re, x)) for x in names & {"I", "M", "S", "X"})
            out[node.args[0].value, flags, "match" if "match" in f.attr else "search"] = f"{path.name}:{node.lineno}"
    for m in pkgutil.walk_packages(ww_scraper.__path__, "ww_scraper."):
        if m.name.endswith("__main__"):
            continue
        for name, value in vars(importlib.import_module(m.name)).items():
            values = value if isinstance(value, (list, tuple)) else value.values() if isinstance(value, dict) else [value]
            for v in (x for item in values for x in (item if isinstance(item, (list, tuple)) else [item])):
                if isinstance(v, re.Pattern):
                    how = "search" if (v is not value or name in searched) and name not in ANCHORED else "match"
                    out[v.pattern, v.flags, how] = f"{m.name}.{name}"
    return out


def slow(pattern, flags, how) -> str:
    call = getattr(re.compile(pattern, flags), how)

    def secs(text):
        text, best = text.encode() if isinstance(pattern, bytes) else text, 9.0
        for _ in range(3):
            t = time.process_time()
            call(text)
            best = min(best, time.process_time() - t)
            if best < 0.01:
                break
        return best
    for head in HEADS:
        for piece in PIECES:
            took = secs(head + piece * (8000 // len(piece)) + "\0")
            if took > 0.01 and took > 8 * secs(head + piece * (2000 // len(piece)) + "\0"):
                return f"{took:.3f} s on {head!r} + {piece!r} * n"
    return ""


def test_patterns_take_linear_time():
    """In a process of its own: an exponential pattern would never come back."""
    path = os.pathsep.join(filter(None, (str(ROOT.parent), os.environ.get("PYTHONPATH"))))
    try:
        out = subprocess.run([sys.executable, __file__], capture_output=True, text=True, timeout=120, check=True,
                             env=dict(os.environ, PYTHONPATH=path)).stdout
    except subprocess.TimeoutExpired as e:
        raise AssertionError("no end: " + (e.stdout or b"").decode().splitlines()[-1]) from None
    assert "SLOW" not in out, [line for line in out.splitlines() if "SLOW" in line]
    assert out.count("\n") > 120


HTML = ["<", "<a", "<a ", "<a b='", '<a b="x', "<!--", "<!-- a -- ", "<!", "<![CDATA[", "<?", "</", "</a", "&", "&#", "<script>", "<script",
        "</script", "<title>", "<textarea>", "<p>", "<li>", "<td>", "<table>", "<div style='", "<div hidden>", "<div style='font-size:0'>",
        "<template>", "<select><option>", "<pre>```", "a@", "a.", "+1", "x " * 40 + "<b>"]


@pytest.mark.parametrize("piece", HTML)
def test_page_readers_take_linear_time(piece):
    from ww_scraper.compliance import redact_pii
    from ww_scraper.extract import parse_html
    from ww_scraper.reading import Page
    from ww_scraper.render import needs_render, visible_words
    from ww_scraper.usage import scan_head
    text = piece * (80_000 // len(piece))
    t0 = time.process_time()
    page = parse_html("<body>" + text, "https://a.test/", hidden=True)
    scan_head(text)
    needs_render(text)
    visible_words(text)
    redact_pii(text)
    page = Page({"url": "https://a.test/", "markdown": page.markdown + text}, "d:0")
    page.read()
    page.read(find="alpha beta 12")
    page.check(["not on this page at all", "a ... b"])
    assert time.process_time() - t0 < 6


if __name__ == "__main__":
    for (pattern_, flags_, how_), where_ in patterns().items():
        print(where_, how_, repr(pattern_)[:100], flush=True)
        found = slow(pattern_, flags_, how_)
        if found:
            print("SLOW", where_, how_, repr(pattern_)[:160], found, flush=True)
