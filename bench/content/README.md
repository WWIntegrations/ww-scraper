# The main content of real pages

What `website-content-crawler` and `read-page` keep of a page, and the text of an article alone, which `articles` stores
(`parse_html(..., article=True).article`): measured on real pages whose content people have marked. The generated pages in
[`measurements/main-content`](../../measurements/main-content/README.md) only test that nothing breaks: there 2.0.0 gets every
word right, and that says little about the web.

Two public sets, made by others:

- [WCXB](https://github.com/Murrough-Foley/web-content-extraction-benchmark), the Web Content eXtraction Benchmark by Murrough
  Foley (CC BY 4.0): 2,008 pages of 1,613 domains in seven kinds, split into 1,497 pages to develop with and 511 pages to test
  with. The measure is the F1 of the words of a page, averaged over the pages.
- [article-extraction-benchmark](https://github.com/scrapinghub/article-extraction-benchmark) by Scrapinghub, now Zyte (MIT):
  181 news articles and blog posts. The measure is the F1 of runs of four words over all pages.

Neither is in this repository. The numbers of the other tools are those the two sets publish; none of these tools was run here.
Each version of ww-scraper reads a page the way its actors do. In 2.0.0 that means that text a page hides from its visitors is
kept apart and does not count as content; the two sets count it now and then.

## Result

2.0.0, run on 2026-12-24. Raw numbers: [`results.json`](results.json).

### 511 test pages of seven kinds

| | F1 |
|---|---|
| rs-trafilatura (rules and a trained model) | 0.893 |
| **ww-scraper 2.0.0** | **0.891** |
| trafilatura | 0.833 |
| ww-scraper 1.1.0 | 0.828 |
| dom-smoothie | 0.808 |
| Readability | 0.726 |

### 1,497 development pages, by kind

| | ww-scraper 2.0.0 | 1.1.0 | rs-trafilatura | MinerU-HTML (a language model) | trafilatura | Readability |
|---|---|---|---|---|---|---|
| all | **0.865** | 0.794 | 0.859 | 0.827 | 0.791 | 0.675 |
| article (793) | **0.946** | 0.875 | 0.932 | 0.928 | 0.926 | 0.825 |
| article, the text alone | **0.956** | - | | | | |
| service (165) | **0.856** | 0.774 | 0.844 | 0.824 | 0.763 | 0.604 |
| product (119) | 0.638 | 0.541 | **0.641** | 0.619 | 0.567 | 0.407 |
| collection (117) | **0.718** | 0.679 | 0.716 | 0.506 | 0.553 | 0.445 |
| forum (113) | 0.758 | 0.636 | **0.808** | 0.794 | 0.585 | 0.466 |
| listing (99) | **0.735** | 0.670 | 0.707 | 0.710 | 0.589 | 0.496 |
| documentation (91) | **0.942** | 0.934 | 0.932 | 0.838 | 0.888 | 0.736 |

Precision and recall over all of them: ww-scraper 0.829 and 0.952, rs-trafilatura 0.863 and 0.890. ww-scraper would rather keep
a line too many than lose one.

### 181 articles

| | F1 | precision | recall |
|---|---|---|---|
| rs-trafilatura 9261e08 | 0.970 | 0.951 | 0.990 |
| AutoExtract (a paid service) | 0.970 | 0.984 | 0.956 |
| **ww-scraper 2.0.0, the text alone** | **0.968** | 0.944 | **0.993** |
| go-trafilatura ae7ea06 | 0.960 | 0.940 | 0.980 |
| trafilatura 2.0.0 | 0.958 | 0.938 | 0.978 |
| Readability.js 0.6.0 | 0.947 | 0.914 | 0.982 |
| ww-scraper 2.0.0, the content of the page | 0.923 | 0.861 | 0.995 |
| readability-lxml 0.8.4.1 | 0.922 | 0.913 | 0.931 |
| goose3 3.1.20 | 0.896 | 0.940 | 0.856 |
| ww-scraper 1.1.0, the content of the page | 0.873 | 0.797 | 0.965 |

This set asks for the text of the article alone: the headline, the byline and the captions of pictures count as too much. A reader
of the page sees them, so they are part of its content, and `read-page` keeps them; `articles` has the headline, the author and
the date in fields of their own and stores the text without them. What still stays too much in it are short notes inside of the
text, links to other articles between two paragraphs most of all.

## How the rules were made

The rules in [`ww_scraper/content.py`](../../ww_scraper/content.py) and their numbers were weighed on the 1,497 development pages:
for each rule, how many pages it makes better and how many worse. Most names that look like furniture did not pass: leaving out
everything called `banner`, `teaser`, `tag` or `faq` costs more text than it saves. The misses on the 181 articles were read too,
so those pages are no blind test of 2.0.0.

The rules for the text of an article alone, in [`ww_scraper/article_text.py`](../../ww_scraper/article_text.py), were weighed on the
793 development pages that are articles. The 181 articles were measured while they were made, and what stayed too much there was
read, so 0.968 is no blind number. The blind one is that of the 257 articles among the test pages, measured once, when the rules
were done: 0.955 for the text alone, 0.946 for the content of the page.

The 511 test pages were not looked at, and no rule was changed because of what they gave. The content of the page was measured
there three times: 0.890 when the first rules were done; 0.889 after one of them was changed because of a page of a shop (a
paragraph that stands twice counts as a copy only when the same text stands before it, because two products can have the same
list of ingredients); and 0.891 with the code of 2.0.0, which puts parts that a server sends later in their place, keeps what a
visitor can open, and reads the pages the way the actors do. The first two times hidden text was still counted in.

To change a rule, measure the development pages before and after, page by page: an average that stays the same can hide pages
that lost their text.

## What it does not say

- Both sets are mostly in English, and pages saved as the server sent them. A page that is built by scripts has no text here;
  ww-scraper renders such a page only when asked to.
- The answer is one reader's opinion of what belongs to a page. Customer reviews count as content of a product page in some
  answers; ww-scraper leaves them out like comments, unless `wholePage` is on.
- Word counts do not see whether headings, lists and tables keep their form.

## Run it

```bash
curl -L -o wcxb.tar.gz https://codeload.github.com/Murrough-Foley/web-content-extraction-benchmark/tar.gz/c039d5ee9f5a3a984a0e167e63aacd04e76e78a9
curl -L -o articles.tar.gz https://codeload.github.com/scrapinghub/article-extraction-benchmark/tar.gz/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010
python bench/content/run.py --wcxb wcxb.tar.gz --articles articles.tar.gz
```

The archives are 82 MB and 29 MB; the run takes about a minute. `--code DIR` measures another version of ww-scraper,
`--split dev` only the development pages.
