# Resume after a kill

[`run.py`](run.py) serves the generated 500-page site from [`bench/crawl`](../../bench/crawl/README.md)
(every page also linked as a print view, with parameters in another order, with a trailing
slash and through a redirecting old path, the variants carrying `rel=canonical`), starts
`website-content-crawler` as its own process, kills it with SIGKILL once the request queue has
handled a given number of requests, and resumes it with `ww-scraper run --resume RUN_ID`.
The counts come from the server and the dataset, not from what the crawler reports.

    python measurements/resume/run.py --max-pages 300 --kill-after 150
    python measurements/resume/run.py --max-pages 300 --kill-after 150 --pythonpath OLD_CHECKOUT

## Result

2026-11-28, `minIntervalSecs` 0.5, one request in flight. Raw numbers: [`results.json`](results.json).

| | 0.10.0 | 1.0.0 |
|---|---|---|
| killed after / page limit | 150 / 300 | 150 / 300 |
| items after the resume | 283 | 277 |
| pages saved a second time | **38** | **0** |
| pages the server sent again after the resume | 38 | 0 |
| killed after 40 of 120: pages saved again | 1 | 0 |

What 0.10.0 did: the request queue survived the kill, but what the duplicate guard had
learned did not. The URLs still pending included print views and reordered parameters of
pages the first process had saved; after the resume they looked new, were fetched and saved
again, 38 times in a 300-page run (13% of the dataset). Now each page the guard registers is
written into the same journal line that marks its request handled, and a resumed crawl
replays those lines before it fetches anything.

2.0.0 gives the numbers of 1.0.0 for the 300 pages (2026-12-24).

## What it does not say

A kill between saving an item and the journal line that marks its request handled (one write
apart) still fetches that one page again on resume. The guard's state is replayed, not
the origins a redirected start URL added to the crawl's scope.
