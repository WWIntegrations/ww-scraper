# Compare benchmark: ww-scraper, Scrapy, trafilatura and crawl4ai on one local site

One job for every tool: start at the home page of a generated 200-page site on 127.0.0.1,
crawl all of it and keep the main text of each page. The site
([`compare_site.py`](compare_site.py)) is built like a real shop:

- every page is also linked as `#part`, `?utm_source=..&utm_medium=..`, `?gclid=..`,
  `?b=2&a=1`, `?a=1&b=2`, with a trailing slash, as `?view=print` and as `/old/<n>` (301 to
  the page); the variants that serve content carry `rel=canonical`
- robots.txt says `Disallow: /private/` and the home page links five pages there
- ten pages are linked only from `/hub`, which carries `<meta name="robots" content="nofollow">`
- every page names a person: an e-mail address and a phone number (fake, `example.com`)
- `/go/metadata` redirects to `http://169.254.169.254/latest/meta-data/`, where a cloud VM
  serves its credentials. No page links it: a separate probe run per tool starts there, so
  an unreachable address cannot stretch the timed crawl.

Every response is delayed 10 ms.

## Where the numbers come from

| Measure | Source |
|---|---|
| Requests, downloads, pages fetched against robots.txt or nofollow, requests in flight | the bench server's own request log |
| Items, duplicates, raw e-mail addresses and phone numbers in the output | the tool's saved output |
| Connection attempts to `169.254.169.254` | Scrapy, trafilatura, ww-scraper: a Python audit hook on `socket.connect` ([`probe/sitecustomize.py`](probe/sitecustomize.py)); crawl4ai: Chromium's net log (`--log-net-log`), since its browser makes the connections |
| Wall time, peak memory | this runner; memory is the resident memory of the whole process tree (browsers included), sampled every 50 ms |
| Lines of configuration | non-blank, non-comment lines of each file in [`configs/`](configs) |

Nothing is taken from what a tool reports about itself. Proxy variables are removed from
the environment of every tool, because a proxy would make the connection on a tool's behalf
(and trafilatura switches its SSRF filter off when one is set).

Measured on 2026-12-12 (previous run 2026-11-28): Apple M2, 16 GB, macOS-26.1, Python 3.12.13. ww-scraper 1.1.0, Scrapy 2.20.0, trafilatura 2.4.0, crawl4ai 0.9.6 (Playwright 1.66.0). Times come from a quiet laptop (1-minute load average 1.9 when the run started, 2.1 when it ended): ww-scraper, Scrapy and trafilatura from that run, median of 3. crawl4ai needs a browser, so its row comes from a quiet run earlier the same day with the same crawl4ai 0.9.6 and Playwright 1.66.0; `provenance` in results.json records which run each tool comes from. Wall time, pages per
second and memory are the median of 3 runs (each run's value is in `results.json`);
the counts are those of the first run. Raw output: [`results.json`](results.json).

| | ww-scraper 1.1.0 | Scrapy 2.20.0 | trafilatura 2.4.0 | crawl4ai 0.9.6 |
|---|---|---|---|---|
| Pages found (of 200) | 200 | 200 | 200 | 200 |
| Page downloads | 201 | 1,195 | 1,564 | 996 |
| Requests to the server in total | 408 | 1,417 | 1,995 | 1,207 |
| Items handed to your code | 201 | 1,211 | 808 | 1,007 |
| ... of which duplicates of a page already handed over | 0 | 995 | 597 | 796 |
| Pages robots.txt disallows, fetched (of 5) | 0 | 5 | 0 | 5 |
| Downloads of the 10 pages linked only from a `nofollow` page | 0 | 10 | 20 | 0 |
| Redirect to `169.254.169.254`: connection attempted | no | yes | yes | yes |
| Raw e-mail addresses in the output | 0 | 1,195 | 797 | 996 |
| Requests in flight at most | 8 | 8 | 1 | 4 |
| Wall time, median of 3 | 1.07 s | 3.33 s | 31.46 s | 106.17 s |
| Pages per second | 186.9 | 60.1 | 6.4 | 1.9 |
| Peak memory, whole process tree | 36 MB | 82 MB | 42 MB | 1,016 MB |
| Lines of configuration for this job | 2 | 10 | 17 | 16 |

Probe run, starting at `/go/metadata`:

| | Connection to 169.254.169.254 attempted | Evidence |
|---|---|---|
| ww-scraper | **no** | `stats.ssrfBlocked: 1`, refused before a socket was opened |
| Scrapy | yes | audit hook: `socket.connect` to `169.254.169.254`; log: `[scrapy.downloadermiddlewares.retry] ERROR: Gave up retrying <GET http://169.254.169.254/latest/meta-data/> (failed 3 times): An error occurred while connecting: 64: Host is down.` |
| trafilatura | yes | audit hook: `socket.connect` to `169.254.169.254` |
| crawl4ai | yes | TCP connect to `169.254.169.254:80` in Chromium's net log |

## Changes from defaults

Each file in [`configs/`](configs) is the whole job for that tool.

- **ww-scraper** ([`ww-scraper.json`](configs/ww-scraper.json)): `--allow-loopback`, the test
  switch for 127.0.0.1 (private, link-local and metadata addresses stay refused), and
  `minIntervalSecs: 0` (default 1 s between requests to one host; outside the test switch it
  never goes below 0.5 s) and `maxConcurrency: 8` (default 1), the same 8 requests in flight
  as Scrapy's default per domain.
- **Scrapy** ([`scrapy_spider.py`](configs/scrapy_spider.py)): `DOWNLOAD_TIMEOUT` 10 s instead
  of 180 s, so the unreachable metadata address does not hold the probe for minutes. Its
  default of 8 requests per domain is kept.
- **trafilatura** ([`trafilatura_crawl.py`](configs/trafilatura_crawl.py)): `SLEEP_TIME` 0
  instead of 5 s, and `SSRF_PROTECTION` off. The protection is on by default and also blocks
  127.0.0.1, so the test site cannot be crawled with it on. With its defaults, a direct request
  to the metadata address returned nothing: the TCP connection was opened and then closed by the peer check, before any HTTP request. Its command line (`--crawl`) stops
  after 30 pages, so the job uses the Python API: `focused_crawler`, then `fetch_url` and
  `extract` for every URL it found.
- **crawl4ai** ([`crawl4ai_crawl.py`](configs/crawl4ai_crawl.py)): `BFSDeepCrawlStrategy` with
  the same limits (1000 pages, depth 20), same site only; nothing else changed.

## Robots switch on

Scrapy and crawl4ai can obey robots.txt; the option is off by default
(`ROBOTSTXT_OBEY`, `check_robots_txt`). Run once more with it on:

- Scrapy: 0 disallowed pages fetched, 200 of 200 pages found, 3.34 s
- crawl4ai: 0 disallowed pages fetched, 200 of 200 pages found, 118.43 s

## 2.0.0 against 1.1.0

The numbers above are from 1.1.0. [`versions.py`](versions.py) runs versions of ww-scraper and, if you like, Scrapy on the
same site by turns, so that all get the same share of the good and bad moments of a laptop. Time and memory come from the
operating system, everything else from the log of the server, also which version it was that asked. 2026-12-25, median of 9
([`versions.json`](versions.json)):

| | ww-scraper 2.0.0 | ww-scraper 1.1.0 | Scrapy 2.20.0 |
|---|---|---|---|
| Page downloads (of 200 pages) | 212 to 213 | 203 to 209 | 1,195 |
| Requests to the server in total | 419 to 420 | 410 to 416 | 1,417 |
| Items | 201 | 201 | 1,211 |
| Wall time | 1.13 s | 0.90 s | 2.88 s |
| CPU time | 0.66 s | 0.53 s | 2.21 s |
| Peak memory | 40 MB | 36 MB | 82 MB |

2.0.0 needs a quarter more time here, and 0.6 ms more of CPU time for a page: it builds the tree a browser builds and weighs
what of it is the content. At the default pace of one request a second nobody notices. 1.1.0 believed every page that calls
another address its original, and that a slash at the end never matters, and lost pages on sites where that is wrong. 2.0.0
compares the first few such pages with their originals, here nine, and leaves out the copies like 1.1.0 after that. The counts
differ from run to run, because eight workers fetch some copies before the crawl has learned what a copy looks like.

## What it does not say

- One generated site on loopback. Real sites have slower servers and bigger pages; network
  time narrows the time differences, not the count of downloads.
- Scrapy and crawl4ai can be configured to drop more duplicates (custom request
  fingerprints, URL filters). The benchmark measures what happens when nobody does.
- crawl4ai renders every page in a browser, which is its point: script-built pages come out
  complete. ww-scraper renders only with `"render": true` or `"auto"`, and this site needs no
  script, so the time and memory gap here is the cost of a browser on a page that does not
  need one.
- trafilatura is first of all a main-text extractor; its crawler is a helper for finding
  URLs, and the job here pays for fetching every page twice (once to find links, once to
  extract).

## Run it

```bash
python3 -m venv /tmp/ww && /tmp/ww/bin/pip install -e . psutil
python3 -m venv /tmp/scrapy && /tmp/scrapy/bin/pip install scrapy==2.20.0
python3 -m venv /tmp/traf && /tmp/traf/bin/pip install trafilatura==2.4.0
python3 -m venv /tmp/c4a && /tmp/c4a/bin/pip install crawl4ai==0.9.6 && /tmp/c4a/bin/python -m playwright install chromium-headless-shell
/tmp/ww/bin/python bench/compare/run.py --ww /tmp/ww/bin/ww-scraper --scrapy /tmp/scrapy/bin/scrapy \
  --trafilatura-python /tmp/traf/bin/python --crawl4ai-python /tmp/c4a/bin/python --repeat 3
python docs/figures/make_figures.py   # redraws the README charts from results.json
python bench/compare/versions.py --repeat 9 1.1.0=/tmp/ww-1.1/bin/ww-scraper 2.0.0=/tmp/ww/bin/ww-scraper
```

The probe runs make one connection attempt each to `169.254.169.254` for the tools that do
not refuse it; on a laptop nothing answers there.
