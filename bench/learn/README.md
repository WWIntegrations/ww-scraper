# Learned extraction: wrong values and missing values

`extract` learns from two example pages and then reads pages whose layout has changed. A value
counts as one of:

- **right**
- **wrong**: not the value the page shows for that field, or a value where the page has none
- **missing**: null where the page has a value

Wrong and missing are never added up. A wrong value in a dataset looks like a right one; a null does not.

## Rules, fixed before the learner was written

- Learn from 2 pages of the base layout, test on 50 other records per change, 2 page types (shop, article).
- Release threshold for `extract`: at most 5 wrong values per 1,000 over the held-out changes.
- Held-out changes are run after the learner works on the DEV changes. A later code change
  they lead to is listed below, because from then on that change is no longer held out.

The generator [`pages.py`](pages.py) with both lists of changes was committed before the learner (`95ebd87`).

## Generated pages

Held-out changes, 5,850 values, 2026-12-23. Raw counts: [`compare.json`](compare.json).

| | wrong per 1,000 | found |
|---|---|---|
| ww-scraper `extract` | 0.00 | 97.3% |
| ww-scraper `extract`, `minSignals: 2` | 0.00 | 76.8% |
| AutoScraper 1.1.14, same two examples | 38.12 | 66.7% |
| Scrapling 0.5.4, CSS selectors written by hand, adaptive | 169.23 | 75.0% |

Wrong / missing values per change, out of 450:

| Held-out change | ww-scraper | AutoScraper | Scrapling |
|---|---|---|---|
| new template, JSON-LD kept | 0 / 0 | 0 / 400 | 150 / 150 |
| new template, JSON-LD gone | 0 / 100 | 0 / 400 | 150 / 150 |
| JSON-LD holds the old price or date | 0 / 15 | 0 / 0 | 0 / 0 |
| crossed-out price in the same class | 0 / 0 | 50 / 0 | 50 / 0 |
| related products or comments come first | 0 / 0 | 0 / 0 | 0 / 0 |
| half of the pages in the new template | 0 / 0 | 0 / 197 | 73 / 66 |
| other number format (`PLN 1,234.56`) | 0 / 0 | 0 / 0 | 0 / 0 |
| two fields gone from the page | 0 / 0 | 0 / 0 | 200 / 0 |
| a second "Price:" and "SKU" earlier on the page | 0 / 0 | 0 / 0 | 0 / 0 |
| class names swapped between fields | 0 / 12 | 112 / 88 | 112 / 0 |
| cents in a `<sup>` | 0 / 0 | 11 / 39 | 0 / 50 |
| class names replaced and JSON-LD gone | 0 / 14 | 0 / 400 | 35 / 0 |
| a listing instead of a detail page | 0 / 0 | 50 / 0 | 220 / 0 |

On the DEV changes (same layout, renamed classes, extra wrappers, reordered, no JSON-LD, reworded
labels; 2,700 values) ww-scraper got all right, AutoScraper 0 wrong and 70.4% found, Scrapling 41 wrong and 98.5% found.

## Live shops

22 shops picked before the first run. The truth is each shop's own public `/products.json`; the tool sees two product
pages with the title and the price given, then up to 12 others. robots.txt applies, with 5 s between requests. Counts only,
no content of the shops: [`live.json`](live.json), 2026-12-23, made with [`live.py`](live.py).

| | values | right | wrong | missing |
|---|---|---|---|---|
| ww-scraper `extract` | 88 | 87 | 0 | 1 |
| ww-scraper `extract`, `minSignals: 2` | 88 | 61 | 0 | 27 |

- **Only 5 of the 22 shops could be measured.** Ten answered HTTP 429, four 404 or 403, two had too few products with one
  price, and at one the learner refused the examples. Eight of the ten were asked once more that day, at the same pace, and
  refused again. That is their answer, so nothing was done to get around it.
- One of the five is not held out: the rule for titles was changed after its first pages. Without that shop it is 63 of
  64 right and none wrong.
- None wrong of 88 is little evidence: it fits any true rate up to 3.4% (95% confidence).
- The missing price stands on a page that describes its product as a `ProductGroup`, which neither example did.

### The same pages, read by AutoScraper

Of 11 of these shops three product pages or more were kept: two are the examples, the rest are the test. Nothing was asked for
again. Raw counts: [`compare-shops.json`](compare-shops.json), 2026-12-24.

| | values | right | wrong | missing |
|---|---|---|---|---|
| ww-scraper `extract` | 124 | 99 | 0 | 25 |
| ww-scraper `extract`, `minSignals: 2` | 124 | 71 | 0 | 53 |
| AutoScraper 1.1.14, first value of its list | 124 | 93 | 9 | 22 |
| AutoScraper 1.1.14, only a list of one | 124 | 60 | 7 | 57 |

- 24 of the 25 missing values are of two shops whose pages, as the server sends them, do not show the price: scripts put it
  there. ww-scraper refuses such examples and names the value and the page; AutoScraper learned the name alone. With
  `"render": true` the price is there, which was not tried on these shops.
- The nine wrong values are names: the title of the browser window instead of the name of the product.
- AutoScraper got help: the price of the examples in every spelling a shop uses, a mended parser (the version it
  needs falls over some names of attributes), and `TM` counts as `™`.

### What the generated pages do not show

- The pages, the learner and this comparison have one author. It is a regression test for known kinds
  of change, not a ranking of the tools and not a claim about the web.
- **The first run on the held-out changes had 18 wrong values, 3.08 per 1,000**
  ([`first-run.json`](first-run.json)): all of them on `split_price`, where `49<sup>99</sup>` was read as 4999. That was fixed
  afterwards, so `split_price` is no longer held out and 0.00 is not a held-out result. 3.08 is.
- The learner abstains. On the redesign without JSON-LD it leaves 100 of 450 values empty.
- AutoScraper and Scrapling do other things as well. Scrapling does not learn from values: it got selectors
  written by hand for the base layout, which is more help than the other two get, and its adaptive mode with the default threshold.
  AutoScraper returns lists; taking the first value and taking a value only when there is one gave the same counts.
- The number reading (`1 234,56 zł` to `1234.56`) is ours for every tool.
- AutoScraper 1.1.14 needs beautifulsoup4 4.11.2; with a current one its `build` finds nothing.

## Run it

```bash
python bench/learn/run.py                  # ww-scraper only, standard library plus ww-scraper
python bench/learn/run.py --json out.json

# the comparison, in an environment of its own
pip install autoscraper==1.1.14 scrapling==0.5.4 beautifulsoup4==4.11.2 .
python bench/learn/compare.py --json out.json

# real shops: the pages are kept in DIR, then read by the other tool
python bench/learn/live.py --out live.json --cache DIR
python bench/learn/compare.py --shops DIR --json shops.json
```
