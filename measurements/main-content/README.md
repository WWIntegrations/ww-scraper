# Main content against known answers

[`corpus.py`](corpus.py) generates article pages in nine layouts and writes, for each, the
article's text. The article's words and the words of everything around it (menus, sidebars,
cookie banners, newsletter boxes, comments, related posts, breadcrumbs) come from two
vocabularies that share no word, so each word in the output is either the article or noise.
[`run.py`](run.py) runs `parse_html(...).markdown`, the Markdown `website-content-crawler`
saves, and, with `--trafilatura PYTHON`, trafilatura (an open-source extractor) on the same
pages with comments off.

    python measurements/main-content/run.py --trafilatura /path/to/venv/bin/python

## Result

225 pages, 25 per layout, seed 2026, 2026-11-28. Raw numbers: [`results.json`](results.json).
Recall is the share of the article's words in the output, precision the share of output words
that belong to the article, noise the boilerplate words per page.

| Layout | 0.10.0 precision | 0.10.0 noise | 1.0.0 precision | 1.0.0 noise | trafilatura 2.4.0 precision | trafilatura noise |
|---|---|---|---|---|---|---|
| semantic (`main`, `article`, `aside`) | 100% | 0 | 100% | 0 | 100% | 0 |
| div layout, no semantic tags | 92.0% | 47.9 | 100% | 0 | 100% | 0 |
| div layout with cookie bar and newsletter | 83.8% | 100.7 | 100% | 0 | 100% | 0 |
| `main` holding a sidebar | 96.9% | 18.0 | 100% | 0 | 100% | 0 |
| comments after the article | 77.2% | 148.3 | 100% | 0 | 100% | 0 |
| related posts inside the article | 91.6% | 53.0 | 100% | 0 | 100% | 0 |
| breadcrumbs | 99.5% | 3.0 | 100% | 0 | 100% | 0 |
| ARIA landmark roles | 92.0% | 45.5 | 100% | 0 | 96.4% | 19.5 |
| grid with unnamed blocks | 93.8% | 35.0 | 99.4% | 3.0 | 99.9% | 0.6 |
| **all** | **91.5%** | **50.2** | **99.9%** | **0.3** | **99.6%** | **2.2** |

Recall stays 100% in every layout (trafilatura 99.8%). Seeds 1, 7 and 99 with 100 pages per
layout give the same totals: 99.9% precision, 0.3 noise words per page (0.10.0: 91.5%, 48.9).
2.0.0 chooses the content by new rules: 100% precision, 100% recall and no noise with all four seeds (2026-12-24).
Extraction got no slower: 0.87 ms per page against 1.03 ms on the same 225 pages (median of five
passes, Apple M2), because less is rendered.

What 0.10.0 did: without `<main>` or `<article>` it kept the whole `<body>` minus `nav`,
`footer`, `aside` and forms, so a theme built from `div#header`, `div#sidebar`, `div#footer`
came through whole; with `<main>`, everything inside it stayed, comments and sidebars too.

## What it does not say

The layouts are ones the generator knows, and the rules were written for the same patterns,
so the totals show that those patterns are handled, not how often real sites use them. How the
same code does on 2,189 real pages is in [`bench/content`](../../bench/content/README.md): much
less well. On a page whose sidebar carries no telling name, role or link-list shape (a
`div.col-4` with paragraphs of text), the sidebar still comes through.
