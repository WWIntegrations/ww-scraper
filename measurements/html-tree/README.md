# The tree of a page

What stands where on a page with open, misplaced or broken tags is not a matter of taste: the HTML standard says for every
input which tree comes out, and browsers build that one. web-platform-tests, the test suite browsers are held to, has
1,973 such inputs with their trees. [`run.py`](run.py) builds the tree of ww-scraper for each and compares.

## Result

2026-12-25, ww-scraper 2.0.0, the same in Python 3.10 to 3.15. Counts per file: [`results.json`](results.json), with
the git blob of every test file, because the tests go on changing.

| | tests |
|---|---|
| same tree | 1,704 |
| another tree | 29 |
| not run | 240 |

The 29:

- 11 are about what stands in a `<template>`, which no browser shows and ww-scraper leaves out.
- 6 differ in a space at the beginning of a text.
- 4 expect `<selectedcontent>` to hold a copy of the chosen option. The text of the option would be there twice.
- 5 are pages of frames, or have an end tag `</p>` before anything else: an empty element more or less.
- 2 are characters that Unicode sets aside for programs (U+10FFFE, U+10FFFF). They are dropped on purpose.
- 1 has declarations inside its doctype and differs in a line break behind them.

Not run: 206 tests of `innerHTML`, 28 for browsers with scripts switched off and 6 in which a script changes the page.

## What is compared

Elements, their order and nesting, their attributes and their text. Not compared: comments and doctypes; texts of nothing but
spaces; NUL characters; attributes in SVG and MathML; `<input>`; what stands in `<noscript>`, `<noembed>` and `<noframes>`,
which is text to a browser and markup to ww-scraper; and `html`, `head`, `body`, `tbody` and `colgroup`, which
a page may leave out. A browser adds them then, ww-scraper does not.

These tests were looked at while the reader was written, so they show how much of the standard it covers and are no
sample of the web. Two other checks run with the tests of the package: random broken pages are compared
with the Chrome on the machine ([`tests/test_tree_in_chrome.py`](../../tests/test_tree_in_chrome.py)), and no text may get lost or
appear twice ([`tests/test_tree.py`](../../tests/test_tree.py)).

## Run it

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/web-platform-tests/wpt /tmp/wpt
git -C /tmp/wpt sparse-checkout set html/syntax/parsing/resources
python measurements/html-tree/run.py /tmp/wpt/html/syntax/parsing/resources --show 5
```
