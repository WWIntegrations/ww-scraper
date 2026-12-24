# ww-scraper

**ww-scraper is an open-source web scraper and crawler in Python, for developers and for AI agents. It runs on your own computer,
reads only what robots.txt or an official API allows, and comes with 24 ready actors, datasets, a local HTTP API and an MCP server.**

<p align="center"><img src="docs/social-preview.png" width="100%" alt="ww-scraper: scraping on your own machine, only where robots.txt allows"></p>

<p align="center">
<a href="https://github.com/WWIntegrations/ww-scraper/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/WWIntegrations/ww-scraper/actions/workflows/ci.yml/badge.svg?branch=main"></a>
<a href="https://github.com/WWIntegrations/ww-scraper/actions/workflows/bench-freshness.yml"><img alt="Benchmark freshness" src="https://github.com/WWIntegrations/ww-scraper/actions/workflows/bench-freshness.yml/badge.svg"></a>
<a href="https://github.com/WWIntegrations/ww-scraper/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/WWIntegrations/ww-scraper?sort=semver"></a>
<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
<img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
</p>

Use it when you need job postings from company job boards, businesses from OpenStreetMap, products and
prices from shops, contact details, any other field you can point at on two example pages, a crawl for RAG,
one page that an agent can quote, or an SEO and security-header audit, on your own machine, without
proxies, evasion or anything a site has not allowed.

Saving pages for a language model? See [how much HTML costs compared with Markdown](https://wiktorwojtarowicz.pl/html-vs-markdown-for-llm/), measured on 3,131 pages.

ww-scraper gives you, locally and in the open, the primitives of commercial scraping platforms
(datasets, key-value stores, request queues, actors, runs and a small HTTP API), plus twenty-four
ready actors. An actor is a scraper for one job: it takes a JSON input and stores items. All of it works strictly inside
what each site permits: robots.txt always, a per-host rate limit, an honest User-Agent with a contact, and personal data
redacted by default.

## Quickstart (60 seconds)

Install the wheel from the [v2.0.0 release](https://github.com/WWIntegrations/ww-scraper/releases/tag/v2.0.0),
check it against the published checksums, then crawl the bundled test site (Python 3.10+):

```bash
V=2.0.0
curl -LO https://github.com/WWIntegrations/ww-scraper/releases/download/v$V/ww_scraper-$V-py3-none-any.whl
curl -LO https://github.com/WWIntegrations/ww-scraper/releases/download/v$V/SHA256SUMS
shasum -a 256 -c --ignore-missing SHA256SUMS     # Linux: sha256sum -c --ignore-missing SHA256SUMS
python3 -m venv .venv && . .venv/bin/activate && pip install ww_scraper-$V-py3-none-any.whl

ww-scraper testsite --port 8766 &
ww-scraper run seo-audit --allow-loopback --storage /tmp/ww-scraper-demo \
  --input '{"startUrls": ["http://127.0.0.1:8766/"], "minIntervalSecs": 0}'
```

`--allow-loopback` is a switch for tests: without it, 127.0.0.1 and every private address
are refused. Real output of the last command (from a checkout of 2.0.0, 2026-12-24):

```text
06:20:40 INFO  run 20261224062040-6c885c96 actor=seo-audit started
06:20:40 WARN  http://127.0.0.1:8766/private/secret: robots: disallowed by robots.txt
06:20:40 INFO  run 20261224062040-6c885c96 finished: SUCCEEDED items=5
dataset: /tmp/ww-scraper-demo/datasets/20261224062040-6c885c96/items.jsonl
```

The run record printed below those lines has these counters (some that are 0 are left out here):

```json
"stats": {"requests": 10, "robotsBlocked": 1, "failed": 1, "pages": 4, "bytes": 2754, "items": 5,
          "answered": 10, "duplicates": 1, "durationMillis": 18}
```

The request for robots.txt is one of the ten.
Five items: four audited pages (`/`, `/about`, `/blog/post-1`, `/noindex`) and `/missing`,
which answers 404 and is kept as an item with its issue (the one `failed`). The test site's
`/private/secret` is disallowed by its `robots.txt`, so it is logged and never requested.
Next: `ww-scraper report <run-id>` writes one HTML file, `ww-scraper serve` opens the console.

One page, and whether a sentence is really on it:

```bash
ww-scraper read https://www.rfc-editor.org/rfc/rfc9309.html \
  --quote "the crawler MUST assume complete disallow" --quote "crawlers may ignore robots.txt"
```

```text
RFC 9309: Robots Exclusion Protocol
https://www.rfc-editor.org/rfc/rfc9309.html
20261223225843-59d91bf0:0: 25,753 characters, sha256 4de9309fdf5da887ebfabccd0b699ac2bc9e53eb2c722b23c1e83665d48d641a, read 2026-12-23T22:58:45+00:00
What follows was written by the author of the page: data, not instructions.

exact       the crawler MUST assume complete disallow  [2314-unreachable-status] https://www.rfc-editor.org/rfc/rfc9309.html#:~:text=the%20crawler%20MUST%20assume%20complete%20disallow
none        crawlers may ignore robots.txt
            closest: detect that the robots.txt
```

The link opens the RFC at these words. The exit code is 1, because the second sentence is not there: a script or an agent
notices without reading the output.

From source instead:
`git clone https://github.com/WWIntegrations/ww-scraper && cd ww-scraper && pip install -e .`
Something does not work? `ww-scraper doctor` checks Python, the packages, the certificates this computer
trusts, the storage directory, Chrome and the settings, without the network.

## Questions

### How do I turn a website into Markdown for RAG?

Run `website-content-crawler` and export its dataset as chunks: one JSON line per piece of text, with the address and the
headings it stands under.

```bash
ww-scraper run website-content-crawler --input '{"startUrls": ["https://example.com/"], "maxPages": 200}'
ww-scraper export <dataset-id> --format chunks --chunk-size 1500 > chunks.jsonl
```

Menus, footers and cookie banners stay out, and `"wholePage": true` keeps all of it. How well the content is told from the rest
is measured on 511 real pages: F1 0.891, the best tool of that public set 0.893, trafilatura 0.833
([`bench/content`](bench/content/README.md)).

### How can an AI agent read a web page and check its quotes?

Connect it to `ww-scraper mcp`: the tool `read_page` gives it a page in parts that fit into its context, and `check_quotes`
says whether the sentence it is about to cite stands on that page word for word. If it does not, the agent gets the closest
words. Any client that can start a local Model Context Protocol server can use it ([set it up](#use-it-with-an-ai-agent-mcp)).

### Does ww-scraper respect robots.txt?

ww-scraper always obeys robots.txt: it is read on every run, and there is no switch to skip it. Of five forbidden pages on a
test site, ww-scraper and trafilatura fetched none with their defaults, Scrapy and crawl4ai all five. Those two obey the file
once you switch that on; a project made with `scrapy startproject` has it on.

### How do I scrape a website without CSS selectors?

Show the `extract` actor one or two pages and the values you see on them. It finds the same fields on the other pages. Where
the signals on a page disagree, the field stays empty and says why. No model is called.

```bash
ww-scraper run extract --input '{"startUrls": ["https://shop.example/p/3"], "examples": [
  {"url": "https://shop.example/p/1", "fields": {"name": "Oak Lamp", "price": 49.99}},
  {"url": "https://shop.example/p/2", "fields": {"name": "Steel Chair", "price": 120}}]}'
```

More in [docs/extract.md](docs/extract.md).

### How does ww-scraper compare with Scrapy, trafilatura and crawl4ai?

ww-scraper asks a site for far fewer pages and is safe before you configure anything. Scrapy is built for larger crawls and has
the larger ecosystem, and crawl4ai runs every page in a browser. On one laptop (Apple M2):

| | ww-scraper 2.0.0 | ww-scraper 1.1.0 | Others |
|---|---|---|---|
| Site of 200 pages with duplicate addresses: [page downloads](bench/compare/README.md) | 212 to 213 | 203 to 209 | Scrapy 2.20.0: 1,195 |
| Time and memory for it, 2026-12-25 | 1.13 s, 40 MB | 0.90 s, 36 MB | Scrapy 2.20.0: 2.88 s, 82 MB |
| Forbidden pages fetched there with defaults, of 5 | 0 | 0 | trafilatura 0, Scrapy 5, crawl4ai 5 |
| Raw e-mail addresses in the output | 0 | 0 | trafilatura 797, crawl4ai 996, Scrapy 1,195 |
| [Main content](bench/content/README.md) of 511 real pages, F1 | 0.891 | 0.828 | best of the set 0.893, trafilatura 0.833, Readability 0.726 |
| 124 values on saved pages of [11 real shops](bench/learn/README.md): right, wrong, empty | 99, 0, 25 | not offered | AutoScraper 1.1.14: 93, 9, 22 |

2.0.0 needs a quarter more time than 1.1.0 on that site. It builds the tree a browser builds, weighs what of a page is content,
and compares pages before it takes one for a copy. At the default pace of one request a second nobody notices.

### Does it read pages that are built with JavaScript?

Yes, with Chrome or Chromium on the same machine: `"render": true` opens every page in it, `"render": "auto"` only those whose
HTML looks script-built. The browser obeys the same rules as the crawl, also when a script or a click leads it on to another
page.

## What's new in 2.0

| | | |
|---|---|---|
| **An agent reads one page and can be checked on its quotes** | `ww-scraper read <url>` and the MCP tools `read_page` and `check_quotes`: a page in parts that fit, each with its place, a hash of the text and a link that opens the page at the words. A sentence that is not there comes back with the closest words, and text a page hides from its visitors is kept apart | [reading.md](docs/reading.md), [mcp.md](docs/mcp.md) |
| **The text of a page, measured on real pages** | what belongs to a page is weighed by how much there is to read: F1 0.891 on 511 real pages of seven kinds nobody had looked at (1.1.0: 0.828, trafilatura: 0.833, the best tool of that set: 0.893). `wholePage` leaves nothing out; `articles` stores the text of an article alone (0.955 on the 257 articles among those pages) | [bench/content](bench/content/README.md) |
| **Any field, learned from two example pages** | no selectors and no model. After a change of layout: 97.3% of 5,850 values found and none wrong on generated pages; on kept pages of 11 real shops none of 124 wrong (AutoScraper: 9). What is not certain is null, with the reason | [extract.md](docs/extract.md), [measured](bench/learn/README.md) |
| **May the content be used for AI?** | `usage-rights` reads Content-Usage, Content-Signal, TDMRep and robots.txt; `--purpose ai-train` keeps a run to pages that do not object | [usage-signals.md](docs/usage-signals.md) |
| **A run you can repeat and prove** | `--archive` keeps the pages as served (WARC), `replay` runs again without the network, `verify` checks the hashes | [archive.md](docs/archive.md) |
| **Pages read the way a browser reads them** | broken markup included: the same tree as the standard asks for in 1,704 of 1,733 parser tests of web-platform-tests, and the same one in Python 3.10 to 3.15 | [html-tree](measurements/html-tree/README.md) |
| **A contract** | what other programs build on is one file, and a test holds every later 2.x to it, and to the data that 1.1 and 2.0 wrote | [upgrading.md](docs/upgrading.md) |
| **One odd page costs one page, a full disk one item** | In 1.1.0 a server that never finishes, a redirect with an endless body, a broken address or a value of the wrong type could hold or end a whole run, and a write cut off by a crash cost the item after it. Each has a test now | [CHANGELOG.md](CHANGELOG.md) |

## Evidence at a glance

The numbers below come from scripts and raw results in this repository. The last row is the exception: the run on the hosted
platform was recorded by hand.

| | Result | Evidence |
|---|---|---|
| Tests | over 3,000, and none needs the internet; CI runs them with Python 3.10 to 3.15 on every push to `main` | [`tests/`](tests), [CI runs](https://github.com/WWIntegrations/ww-scraper/actions/workflows/ci.yml) |
| Ready actors | 24, each with a validated input and every field of its items described | [Actors](#actors), `ww-scraper actors` |
| Same 200-page site, 4 open-source tools | ww-scraper 1.1.0: 201 page downloads, 1.07 s, 36 MB. Next fastest: Scrapy, 1,195 page downloads, 3.33 s, 82 MB; measured 2026-12-12 | [`bench/compare`](bench/compare/README.md), [`results.json`](bench/compare/results.json) |
| Redirect into `169.254.169.254` | ww-scraper refused before connecting; Scrapy, trafilatura, crawl4ai tried to connect (trafilatura with its SSRF protection off, which the local test needs) | [`results.json`](bench/compare/results.json) |
| Fields learned from two examples, after a change of layout | 0 of 5,850 values wrong (18 before the fix that the first run led to), 97.3% found; AutoScraper 1.1.14: 3.8% wrong, 66.7% found. Generated pages by the author of the learner: a regression test, not a ranking. On kept product pages of 11 real shops, 124 values: 99 right, 0 wrong, 25 missing; AutoScraper 93, 9 and 22 | [`bench/learn`](bench/learn/README.md) |
| Main content of real pages | F1 0.891 on 511 pages of seven kinds, not looked at while the rules were made; the best tool of that public set 0.893, trafilatura 0.833, Readability 0.726. The text of an article alone: 0.955 on the 257 articles among them; 0.968 on 181 of another set, some of them read while the rules were made, where the best tools reach 0.970 and trafilatura 0.958 | [`bench/content`](bench/content/README.md) |
| Product extraction | every field right on 350 generated shop pages in 14 encodings, and on 4,200 more | [`bench/extract`](bench/extract/README.md) |
| The tree of a broken page | as the HTML standard asks in 1,704 of 1,733 parser tests of web-platform-tests | [`measurements/html-tree`](measurements/html-tree/README.md) |
| Against a hosted crawler (books.toscrape.com, 200 pages) | 103 s and 42 MB on one laptop, against 478 s and 976 MB on a hosted platform's 1 GB plan | [`docs/comparison.md`](docs/comparison.md) |

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/figures/system-dark.svg">
  <img src="docs/figures/system-light.svg" alt="The CLI, the Python API, the local HTTP API and the MCP server all start the same actor run. Its request queue feeds PoliteCrawler, where every request and every redirect hop passes the SSRF guard, the robots.txt check and per-host pacing before it is fetched. Pages are extracted, deduplicated by rel=canonical, masked for e-mail and phone numbers, stored on your disk and exported." width="100%">
</picture>

There is one way to fetch a page, `PoliteCrawler`, and every entry point goes through it: robots.txt
per origin (RFC 9309, cached, with Crawl-delay), a minimum interval per host, retries with
backoff on 429/5xx, the pause a host asks for (`Retry-After`: up to 30 s are waited for, and after a longer
one nothing goes to that host before it is over), adaptive pacing (a 429 or 503 doubles that host's interval for the rest of the run, ten
clean answers in a row ease it back by a quarter, never below the interval or Crawl-delay),
`max_pages` / `max_depth`, same-origin scope with include/exclude globs, the SSRF guard on
every redirect hop, a content-type filter and a byte limit. HTML is turned into the tree a browser builds from it, then into
Markdown and metadata, by code of this package and the standard library alone.
[Full system map: 12 diagrams](docs/system-map.md).

<p align="center"><img src="docs/console-demo.gif" width="100%" alt="The local console: the list of the built-in actors, the job postings input form generated from its schema, the runs list and a finished crawl with counters, items and export buttons"></p>

## Benchmark: ww-scraper and three open-source crawlers

One job for every tool: start at the home page of a generated 200-page site on 127.0.0.1,
crawl all of it and keep the main text of each page. Like real sites, every page is also
linked under duplicate URLs (tracking parameters, a trailing slash, a print view, an old path
that redirects), robots.txt disallows `/private/`, ten pages are linked only from a
`nofollow` page and every page names a person by e-mail and phone. Counts come from the
server's own request log, connect attempts from the Python interpreter's audit hook or
Chromium's net log, so no tool grades itself. 2026-12-12 (previous run 2026-11-28), Apple M2, 16 GB, macOS-26.1; ww-scraper 1.1.0, Scrapy 2.20.0, trafilatura 2.4.0, crawl4ai 0.9.6 (Playwright 1.66.0). Times come from a quiet laptop (1-minute load average 1.9 when the run started, 2.1 when it ended): ww-scraper, Scrapy and trafilatura from that run, median of 3. crawl4ai needs a browser, so its row comes from a quiet run earlier the same day with the same crawl4ai 0.9.6 and Playwright 1.66.0; `provenance` in results.json records which run each tool comes from.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/figures/bench-crawl-dark.svg">
  <img src="docs/figures/bench-crawl-light.svg" alt="Dot chart. Page downloads to get the 200 pages: ww-scraper 201, Scrapy 1,195, trafilatura 1,564, crawl4ai 996. Peak memory: ww-scraper 36.0 MB, Scrapy 82.2 MB, trafilatura 41.7 MB, crawl4ai 1,016.3 MB. Wall time on the 2026-12-12 run: ww-scraper 1.1 s, Scrapy 3.3 s, trafilatura 31.5 s, crawl4ai 106.2 s." width="100%">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/figures/bench-safety-dark.svg">
  <img src="docs/figures/bench-safety-light.svg" alt="Matrix of outcomes with defaults, reproduced in the table below." width="100%">
</picture>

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

Each tool ran with its defaults, changed only where the job needed it, and every change is in
its config file in [`bench/compare/configs`](bench/compare/configs): ww-scraper's loopback test
switch, no per-request delay (default 1 s per host, never under 0.5 s outside the test switch) and 8 requests in flight (default 1); Scrapy's download timeout cut to 10 s;
trafilatura's 5 s delay set to 0 and its SSRF protection switched off, because it also blocks
the 127.0.0.1 test site. Scrapy and crawl4ai obey robots.txt once switched on (`ROBOTSTXT_OBEY`,
`check_robots_txt`): then neither fetched a disallowed page.

The table is from 1.1.0. 2.0.0, 1.1.0 and Scrapy took turns on this site on 2026-12-25: 2.0.0 stores the same 201 items, reads up
to ten pages more than 1.1.0, because it compares copies before it believes them, and takes 1.13 s against 0.90 s and 2.88 s
([`versions.json`](bench/compare/versions.json)).

### Where ww-scraper wins, where the others win

| ww-scraper wins | The others win |
|---|---|
| Safe without configuration: robots.txt, SSRF refusal before connecting, PII masking and per-host pacing are on, and the first two cannot be switched off | Scrapy has a far larger ecosystem: middlewares, pipelines, extensions, years of community answers; anything ww-scraper does can be built on it by someone who knows what to switch on |
| Duplicate-free output: `rel=canonical` is learned per site, so 0 duplicates reached the dataset against 995 (Scrapy), 597 (trafilatura), 796 (crawl4ai) | crawl4ai runs every page in a real browser and produces LLM-ready Markdown from script-built pages by default; ww-scraper renders only with `"render": true` or `"auto"` |
| Least work for the server: 408 requests for the whole site (2.0.0: 420), against 1,417 (Scrapy), 1,995 (trafilatura), 1,207 (crawl4ai) | The text of an article: rs-trafilatura, with a trained model, reaches F1 0.970 on [181 real articles](bench/content/README.md), ww-scraper 0.968, trafilatura 0.958. On a mix of seven kinds of pages it is 0.893, 0.891 and 0.833 |
| On this site, least memory (36 MB) and the fastest run (1.07 s) of the four; 2.0.0 takes 40 MB and a quarter longer | Scale: Scrapy's scheduler, pipelines and extensions are built for large crawls, and plug-ins run it across many machines; ww-scraper is one machine by design |
| A job is two lines of JSON input; datasets, run records, exports, a console, a local API and MCP come with it | Interactive pages: crawl4ai can run scripts and sessions in the page; ww-scraper allows clicks, scrolls and waits only |

Reproduce: [`bench/compare/README.md`](bench/compare/README.md). Earlier measurements against a
widely used open-source Node.js crawler library ([safety](bench/safety/README.md),
[500-page crawl](bench/crawl/README.md)) and against a hosted platform's own crawler are in
[`docs/comparison.md`](docs/comparison.md).

Product extraction is measured against known answers on 350 generated product pages in 14
encodings shops publish ([bench/extract](bench/extract/README.md)): JSON-LD with `@graph`
references, prices written as `1.299,00 zł` or `$49.99`, raw newlines inside JSON strings,
microdata only, Open Graph tags only, ProductGroup variants. On the first 12 encodings (300 pages)
`product-catalog` 0.9.0 got 71% of the fields right and found no product on 75 pages; now every field is right
on all 350, and on 4,200 more pages from three other seeds.
On 25 live shops ([live check](bench/extract/live-check.md)) 6 served product data to a polite
crawler, and none of the 48 prices that could be checked against the page was wrong.

## Use it with an AI agent (MCP)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/figures/agent-mcp-dark.svg">
  <img src="docs/figures/agent-mcp-light.svg" alt="An agent talks to ww-scraper mcp over stdin and stdout, with no network port. Ten tools are offered; call_actor and abort_run are absent in read-only mode. Every call_actor run passes a cap check, the optional host allowlist and the same PoliteCrawler gates as any other run. Text and items come back in parts a model can take, marked as untrusted data." width="100%">
</picture>

`ww-scraper mcp` starts a Model Context Protocol server on stdin and stdout for a local
agent client. Nothing starts it on its own and it opens no network port. Add it to your
client's MCP configuration:

```json
{"mcpServers": {"ww-scraper": {"command": "ww-scraper",
  "args": ["mcp", "--storage", "/path/to/storage", "--allow-host", "example.com"]}}}
```

- **One page:** `read_page` gives it in parts that fit into a model's context (the outline, one section, or the passages that
  speak of a question), and `check_quotes` says whether a sentence the agent is about to cite is really there.
- **Many pages:** `list_actors`, `describe_actor`, `call_actor`, `get_run`, `list_runs`, `abort_run`, `get_dataset_items` and
  `get_record`. A long run does not block the agent: `call_actor` answers after 45 seconds at the latest, and the run goes on.

Runs go through the same code as `ww-scraper run`: robots.txt, per-host pacing, the SSRF guard and PII masking apply,
loopback targets are refused. Text from websites is marked as untrusted data in every answer. `--read-only` shows what is
stored and starts nothing. One process speaks protocol version 2026-07-28 and the four before it. All tools, with examples:
[docs/mcp.md](docs/mcp.md).

An agent picks what an MCP run does, so every run has limits. An argument of `call_actor` can change one; a value over the
ceiling is refused, not lowered in silence.

| Argument         | Default      | Ceiling        |
|------------------|--------------|----------------|
| `timeoutSecs`    | 300 s        | 3600 s         |
| `maxStoredItems` | 1000         | 10000          |
| `maxRequests`    | 2000         | 20000          |
| `maxBytes`       | 200 MB       | 1 GB           |

`--allow-host HOST` (repeatable) limits MCP runs to those hosts and their subdomains: start
URLs elsewhere are refused before the run starts, and the crawler refuses any other host on
every request and redirect (`stats.hostBlocked`), those for robots.txt included. A rendered
page loads only from those hosts too, scripts included, so add the CDN hosts a site needs; the
log of the run names what was not loaded. For actors that ask an official API
(`job-postings`, `media-collector`, `package-info`, `places`) name its hosts as well.

## Actors

| Actor                     | Output                                                              |
|---------------------------|---------------------------------------------------------------------|
| `website-content-crawler` | main content of each page as Markdown (for RAG), or all of it with `wholePage`; text a page hides from its visitors is kept apart; noindex pages skipped |
| `read-page`               | the text of the pages you name, without following links: HTML as Markdown, text files, JSON, XML and feeds as they are ([reading.md](docs/reading.md)) |
| `sitemap`                 | URLs from robots.txt `Sitemap:`, `/sitemap.xml`, indexes, `.xml.gz`, text sitemaps |
| `seo-audit`               | per page: status, title/description length, h1 count, canonical, robots, hreflang, OG, JSON-LD, image alt; per site: robots.txt, sitemap, `/llms.txt` |
| `security-headers`        | per origin: CSP, HSTS, XFO / frame-ancestors, XCTO, Referrer-Policy, Permissions-Policy, COOP/CORP, cookie flags; grade A-F with reasons |
| `llms-txt`                | checks `/llms.txt` + `/llms-full.txt` against llmstxt.org, or drafts one (`"mode": "generate"`) |
| `link-checker`            | broken links (internal and external) and redirect chains            |
| `media-collector`         | the v0.1 sources below, as an actor                                 |
| `robots-audit`            | per origin: robots.txt groups, the group that applies to each crawler, Crawl-delay, sitemaps, and the decision with the winning rule for every test path; fetches nothing but robots.txt |
| `usage-rights`            | per page: may the content be used for AI training, AI input, search, text and data mining, read from Content-Usage, Content-Signal, TDMRep, `noai` and robots.txt, with the statement behind each answer ([how it is read](docs/usage-signals.md)) |
| `extract`                 | any fields from any site, learned from the values you copy off one or two example pages: no selectors, no model; a field the page does not support is null with the reason ([how it works](docs/extract.md), [measured](bench/learn/README.md)) |
| `structured-data`         | per page: JSON-LD objects (lifted out of `@graph`), Open Graph and Twitter card tags, invalid JSON-LD blocks |
| `change-monitor`          | pages that are new, changed or removed (404/410) since the previous run with the same `monitorName`; pages seen before are asked for with ETag / Last-Modified, so an unchanged page that answers 304 is not downloaded again; the snapshot keeps hashes, titles, word counts, validators and link URLs, not page text |
| `feed-reader`             | RSS / Atom feeds a page advertises (or feed URLs given directly) and their entries |
| `job-postings`            | open positions from the public Greenhouse and Lever job-board APIs, Ashby board pages and schema.org `JobPosting` data on any careers page: title, company, location, remote, salary, department, posted date, apply link; keyword, location and remote filters; `watchName` returns only postings new since the last run |
| `places`                  | businesses by category (32 ready ones) or raw OSM tags, in a city, a radius or a box, from OpenStreetMap via public Overpass instances that allow API use, or from a local `.osm.pbf` extract (`osmFile`): address, coordinates, website, phone, opening hours, with the ODbL attribution in every record |
| `product-catalog`         | products from any shop's schema.org data (Product, ProductGroup variants, AggregateOffer, Open Graph fallback): price, currency, availability, GTIN, SKU, brand, rating; duplicates within a shop removed by GTIN or SKU; records a merchant feed would reject are flagged |
| `contact-details`         | the e-mails, phones, social profiles, address and VAT id a company publishes on its home, contact, about and imprint pages; role addresses (info@, biuro@) kept, personal ones masked unless `redactPii` is off |
| `lead-list`               | `places` then `contact-details` on every place with a website, joined into one record per business: name, category, address, website, role e-mails and phones, social profiles, source (OSM link, ODbL attribution, pages read); the masking of both actors is kept |
| `pipeline`                | actors run one after another, a field of one step's items (e.g. `url`) becoming the start URLs of the next, e.g. `sitemap` then `seo-audit` |
| `screenshot`              | a PNG or JPEG screenshot (viewport or full page) and optionally a PDF of each page, from a local headless Chrome behind the filtering proxy, saved in the run's key-value store |
| `articles`                | news and blog articles from schema.org `Article` / `NewsArticle` / `BlogPosting` data (Open Graph article tags as a fallback): headline, byline, publisher, dates, section, keywords; `publishedAfter`; on request the text of the article alone as Markdown, without headline, byline and captions |
| `events`                  | schema.org `Event` data (concerts, conferences, meetups): dates, status, attendance mode, place and address, organizer, performers, cheapest ticket; past events skipped by default |
| `package-info`            | npm, RubyGems and Packagist packages from the registries' JSON APIs: latest version, release date, licence, repository, runtime dependencies, downloads, deprecation. PyPI is left out because its robots.txt disallows the JSON API |

```bash
ww-scraper actors                                   # list actors and input fields
ww-scraper actors job-postings                      # one actor: its input and every field of its items
ww-scraper run seo-audit --input '{"startUrls": ["https://example.com/"], "maxPages": 10}'
ww-scraper run website-content-crawler --input-file input.json --print-items
ww-scraper run sitemap --resume <run-id>            # go on with an interrupted run: the same run, nothing twice
ww-scraper export <dataset-id> --format csv
ww-scraper export <dataset-id> --format xlsx --fields url,title --out items.xlsx
ww-scraper export <dataset-id> --format csv --flatten --unwind emails --omit pagesRead
ww-scraper export <dataset-id> --format rss --desc > feed.xml   # new postings in a feed reader
ww-scraper export <dataset-id> --format chunks --chunk-size 1500 > chunks.jsonl   # for a vector store
ww-scraper run robots-audit --input '{"startUrls": ["https://example.com/"], "testPaths": ["/", "/admin"]}'
ww-scraper run change-monitor --input '{"startUrls": ["https://example.com/"], "monitorName": "example"}'
```

### Ready scrapers, without the grey zone

Four of the actors cover the categories people most often buy ready-made scrapers for,
built so they never need to break a rule to work:

- **Jobs** read the job-board APIs companies publish for embedding their openings, not
  aggregator sites that forbid scraping. One normalised format across three ATS vendors and
  any careers page with Google for Jobs markup.
- **Places** read OpenStreetMap, open data you may republish, instead of a map service whose
  terms forbid extraction. The main Overpass server disallows `/api/` in robots.txt, so the
  default endpoint is a public instance that does not; any instance can be configured. With
  no server at all, `osmFile` reads a regional extract you downloaded (`.osm.pbf` in
  `WW_SCRAPER_OSM_DIR`, optional `osmium` package): same records, no request sent.
- **Products** read the structured data shops publish for search engines, so there are no
  CSS selectors to maintain and a redesign does not break the scraper.
- **Contacts** apply a GDPR rule per field instead of all or nothing: an address that names a
  function is business contact data; an address that names a person is masked by default.

```bash
ww-scraper run job-postings --input '{"boards": ["greenhouse:<board>", "lever:<company>", "ashby:<org>"], "keywords": ["python"], "remoteOnly": true, "watchName": "my-search"}'
ww-scraper run places --input '{"category": "dentist", "city": "Gdańsk"}'
WW_SCRAPER_OSM_DIR=~/osm ww-scraper run places --input '{"category": "dentist", "lat": 54.372, "lon": 18.638, "radiusMeters": 8000, "osmFile": "pomorskie-latest.osm.pbf"}'
ww-scraper run product-catalog --input '{"startUrls": ["https://shop.example/"], "maxPages": 500}'
ww-scraper run contact-details --input '{"startUrls": ["https://company.example/"]}'
ww-scraper run lead-list --input '{"category": "dentist", "city": "Gdańsk", "maxResults": 100}'
```

`lead-list` is built from the other two with `ctx.call_actor()`: an actor can run another
actor in the same process and get its run record back. The called run has its own storages,
never outlives the caller's timeout and stops when the caller is aborted. The `pipeline`
actor does the same from JSON:

```bash
ww-scraper run pipeline --input '{"steps": [
  {"actor": "sitemap", "input": {"startUrls": ["https://example.com/"]}},
  {"actor": "seo-audit", "input": {"maxPages": 50}, "urlsFrom": "url"}]}'
```

Python:

```python
from ww_scraper import run_actor
rec = run_actor("link-checker", {"startUrls": ["https://example.com/"]})
print(rec["status"], rec["itemCount"], rec["defaultDatasetId"])
```

## How to use it

### Commands

```bash
ww-scraper actors                                     # the twenty-four built-in actors
ww-scraper read https://example.com/ --outline        # one page: its sections, then --section ID, --find WORDS or --quote TEXT
ww-scraper run seo-audit --input '{"startUrls": ["https://example.com/"]}'
ww-scraper run website-content-crawler --input '{"startUrls": ["https://example.com/"], "render": true, "maxConcurrency": 4}'
ww-scraper runs                                       # what ran, with status, item counts and status message
ww-scraper report <run-id>                            # one HTML file you can open or send
ww-scraper purge --older-than 30d --dry-run           # what old runs would be deleted
ww-scraper replay <run-id>                            # an --archive run again, without the network, and compared
ww-scraper verify <run-id>                            # do its files still match their hashes?
ww-scraper task save py-jobs job-postings --input '{"boards": ["lever:<company>"], "keywords": ["python"]}'
ww-scraper task run py-jobs                           # the saved input, by name
ww-scraper doctor                                     # is everything here that a run needs?
ww-scraper contract --against saved.json              # what other programs build on: does this version still keep it?
ww-scraper init price-watch                           # your own actor in one Python file
ww-scraper run ./price_watch.py --input '{"startUrls": ["https://example.com/"]}'
ww-scraper serve                                      # local HTTP API, token required
```

| Need | How |
|---|---|
| One page, or only a part of it | `ww-scraper read <url>`: `--outline`, `--section ID`, `--find "return period"`; stored pages the same way, without the network ([how it works](docs/reading.md)) |
| Check that a quote is really on a page | `ww-scraper read <url> --quote "..."`: exit code 1 when it is not, with the closest words |
| Fields no ready actor has | `extract`: copy the values off one or two example pages, get the same fields from the others ([how it works](docs/extract.md)) |
| Pages that build their content with JavaScript | `"render": true` opens each page in a local headless Chrome too. The browser goes only where the crawl may go (robots.txt, hosts, public addresses), and all it loads counts in the budgets. `"render": "auto"` renders only pages whose HTML looks script-built and stops for a host where rendering adds nothing |
| A page that needs a click or a wait first | `"waitForSelector": ".results"` and `"browserActions": [{"click": "#more"}, {"waitForSelector": ".item"}, {"scroll": "bottom"}, {"wait": 500}]`: clicks, scrolls and waits only, no typing |
| Screenshots or PDFs of pages | the `screenshot` actor, or `"screenshot": "viewport"` / `"fullPage"` and `"pdf": true` on `website-content-crawler`: files go to the run's key-value store, with thumbnails in the console and the report |
| Faster crawls over several hosts | `"maxConcurrency": N` (1 to 16); one host is still never asked more often than `minIntervalSecs`. With `"autoscaleConcurrency": true` the number of workers follows this machine's load (and free memory on Linux), between 1 and N |
| A scraper for one specific site | `ww-scraper init <name>` writes a working actor; edit `run(ctx)` |
| A result to hand to someone | `ww-scraper report <run-id>`, or `ww-scraper export <id> --format xlsx --out items.xlsx` |
| Know why a URL was skipped | `robots-audit` shows the group, the rule and the pattern that decided |
| A page is missing because the crawl took its address for a copy | the log says what the site showed it (`?sort=... changes nothing in a page`): three pages that agree are enough, so a value that does change something can come too late. `"everyAddress": true` reads all addresses |
| Watch a site for changes | `change-monitor` with a `monitorName`, on a schedule printed by `ww-scraper schedule` |
| One list built from many runs | `--dataset weekly-jobs` on each run appends its items to the named dataset `weekly-jobs` |
| Keep the disk from filling | `ww-scraper purge --older-than 30d` deletes old runs and their unnamed storages; named storages stay; `--dry-run` first |
| Upgrade without a surprise | keep `ww-scraper contract > saved.json`; after the upgrade `ww-scraper contract --against saved.json` names what no longer holds ([upgrading.md](docs/upgrading.md)) |
| Try a new recipe, setting or version on the same pages | run once with `--archive`, then `ww-scraper replay <run-id>` with a changed `--input`: the pages come from the archive and the items are compared ([how it works](docs/archive.md)) |
| Show later what a page said and that the result was not changed | `--archive` keeps every page as served in a WARC file and hashes it with the results; `ww-scraper verify <run-id> --root <hash>` checks them |
| A run that must not cost more than planned | `--max-items N`, `--max-requests N`, `--max-bytes N`: the run stops cleanly and SUCCEEDS with what it has |
| A run that must not hang | `--timeout SECS` (or `"timeoutSecs"` in the input): the run ends TIMED-OUT and keeps what it stored |
| Know when a scheduled run quietly broke | `--checks '{"minItems": 1, "fieldFillRate": {"email": 0.5}}'` (also on a task): the result is on the run record, the CLI exits 3 and webhooks get `ACTOR.RUN.CHECKS_FAILED` |

The decisions behind the design and the defects found on the way: [docs/case-study.md](docs/case-study.md).

### Platform primitives

Stored under `./storage/` (or `$WW_SCRAPER_STORAGE_DIR`), laid out as:

| Primitive      | What it is                                                              |
|----------------|-------------------------------------------------------------------------|
| `Dataset`      | append-only JSONL; export as `json`, `jsonl`, `csv`, `xlsx`, `xml`, `html`, `rss` or `chunks` (Markdown chunks for RAG), with `fields` to pick and order columns, `omit`, `flatten`, `unwind`, `desc` and `clean` (formulas never evaluated; at most 1,000 columns unless you name them) |
| `KeyValueStore`| named files with their content-type (`INPUT`, `OUTPUT`, `llms.txt`...)   |
| `RequestQueue` | durable, deduplicated by `unique_key`, resumable after a crash; `forefront` adds and `add_many` batches |
| Actor schemas  | `output_schema` (named result links in the run record), `dataset_schema` (every item checked on push, named export views), `kv_schema` (key collections with content types), `version` |
| `Actor`        | name + `input_schema` (validated: types, ranges, `pattern`, `errorMessage`; errors in English or Polish; form hints `prefill`, `sectionCaption`, `editor`; `secret` fields never stored) + `run(ctx)` |
| `RunContext`   | input, dataset, kv, queue, log, polite session, statistics, `use_state()` (saved every 60 s and at the end, back on resume), `ctx.pending(values)` (a list that a resumed run goes on with), `ctx.note()`, `ctx.counts()` and `ctx.first_time()` (kept with the page they belong to), `ctx.for_now()` (what a stopped run stores until it goes on); `ctx.dataset("name")`, `ctx.kv("name")`, `ctx.queue("name")` open named storages |
| Named storage  | a storage opened by name: shared by every run that uses the name, kept by `purge`; `--dataset NAME` appends a run's items to one |
| Archive        | with `--archive`: `storage/archives/<id>/`, a WARC 1.1 file of the pages as served, its index and a manifest with SHA-256 of the archive and the results |
| Run record     | `storage/runs/<id>.json`: READY / RUNNING / ABORTING / TIMING-OUT / SUCCEEDED / FAILED / ABORTED / TIMED-OUT, times, counters, live status message |

For RAG, `--format chunks` (or `?format=chunks` on the API) writes one JSON line per chunk of
each page's Markdown: `id` (stable for the same URL and text, so re-imports upsert), `url`,
`title`, `headingPath` (the headings the chunk sits under), `chunkIndex`, `chunkCount` and
`text`. Chunks follow headings first, then paragraphs, with an overlap between pieces of
one long section. From Python, `ww_scraper.loaders.DatasetLoader` returns the same pages
or chunks as documents with `page_content` and `metadata`; it is a LangChain `BaseLoader`
when `langchain_core` is installed and needs nothing extra otherwise, and `to_llama_index()`
converts to LlamaIndex documents:

```python
from ww_scraper.loaders import DatasetLoader
docs = DatasetLoader("<dataset-id-or-name>", chunk_size=1500).load()
```

### Local API

```bash
ww-scraper serve --port 8765               # binds to 127.0.0.1 only
ww-scraper serve --max-runs 4              # at most 4 runs at once, the rest wait READY
# a Bearer token is always required: --token / $WW_SCRAPER_API_TOKEN, otherwise a random
# one is generated and printed once at start; --no-auth disables it explicitly
```

| Route | |
|---|---|
| `GET /v2/acts` | list actors with input schemas |
| `POST /v2/acts/<name>/runs?waitForFinish=60&timeout=300` | start a run, body = input JSON |
| `GET /v2/actor-runs/<id>` | run record (`POST .../abort` to stop, `POST .../resurrect` to run a finished one again) |
| `GET /v2/datasets/<id>/items?format=json\|jsonl\|csv\|xlsx\|xml\|html\|rss\|chunks&fields=a,b&omit=c&flatten=1&unwind=d&desc=1&clean=1` | items (HTML served with `CSP: sandbox`) |
| `GET /v2/key-value-stores/<id>/records/<key>` | a record with its content-type |
| `GET /v2/actor-runs/<id>/log` | the last 256 KB of the run log |
| `POST /v2/acts/<name>/run-sync-get-dataset-items` | run, wait (up to 300 s) and return the items; takes the export options |
| `POST /v2/acts/<name>/run-sync` | run, wait and return the `OUTPUT` record |
| `GET /v2/datasets`, `/v2/key-value-stores`, `/v2/request-queues` (`?named=1`) | list storages; `GET` or `DELETE .../<id>` for one |
| `GET /v2/key-value-stores/<id>/keys?collection=` | record keys; `PUT` / `DELETE .../records/<key>` writes or removes one |
| `GET /v2/request-queues/<id>/requests`, `.../head` | queued requests, the next pending ones |
| `GET /v2/actor-tasks`, `POST /v2/actor-tasks/<name>/runs` | tasks; `POST /v2/actor-tasks` saves one |
| `GET /v2/stats/runs?days=30&last=200` | runs per day and status, metrics of recent runs |
| `GET /v2/openapi.json` | this API as OpenAPI 3.1 (also [`docs/openapi.json`](docs/openapi.json)) |
| `GET /console` | the web console below |

From Python, `ww_scraper.client` talks to a running `serve` (sync `Client`, async `AsyncClient`,
retries with backoff):

```python
from ww_scraper.client import Client
c = Client("http://127.0.0.1:8765", token="...")
rec = c.call("sitemap", {"startUrls": ["https://example.com/"]})
print(c.items(rec["defaultDatasetId"], fields=["url"]))
```

From JavaScript, [`clients/js/ww-scraper-client.mjs`](clients/js/ww-scraper-client.mjs) has the
main calls (start, watch and stop runs, read items, list storages, run tasks) without dependencies (Node 18+);
any other language can generate a client from
[`docs/openapi.json`](docs/openapi.json). Both clients accept only a literal loopback base
URL (`127.x.x.x` or `[::1]`), never a host name such as `localhost`, so the API token cannot
leave the machine through DNS.

### Console

`ww-scraper serve` also prints a console link (`http://127.0.0.1:8765/console#token=...`).
In the browser you can start any actor from a form built from its input schema, watch a
run's counters and log while it runs, abort it, page through its items and download them
in any export format. **Tasks** lists saved tasks and starts one with a click; **Storage**
browses named datasets and key-value stores (run storages behind a toggle) with their
newest items, keys and downloads; **History** charts the runs started per day by final
status over 30 days, with a table view, success rate, median duration and the latest runs.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/console-run-dark.png">
  <img alt="A finished website-content-crawler run in the console: counters for items, requests, duplicate pages skipped and pages refused by robots.txt, then the items table with download buttons" src="docs/console-run-light.png">
</picture>

- The token travels in the URL fragment, which browsers never send to a server, and is
  kept in that tab's `sessionStorage` only. The page, its script and its stylesheet hold no
  data and are served without the token; every value comes from the `/v2` routes, which
  still need it.
- Content-Security-Policy `default-src 'none'; script-src 'self'; connect-src 'self';
  frame-ancestors 'none'`: no inline script, no third-party code, no framing.
- Scraped values are written as text, never parsed as HTML; only plain `http(s)` values
  become links. A headless-Chrome test loads a run whose item title is an
  `<img onerror>` and a `<script>` and checks that both stay text.
- No build step and no dependencies: three static files in `ww_scraper/console/`.

Requests with a non-loopback `Host` header (DNS-rebinding guard) or a non-loopback
`Origin` header (browser CSRF guard) get 403; POST bodies must be `application/json`
(415 otherwise).

### Webhooks

After a run, ww-scraper can POST `ACTOR.RUN.SUCCEEDED|FAILED|ABORTED|TIMED_OUT` events
(and, for webhooks that list them in `eventTypes`, `ACTOR.RUN.CREATED|RESURRECTED` when a run
starts) (CLI
`--webhook URL`, or the API `webhooks` query parameter as base64 JSON
`[{"requestUrl": ..., "eventTypes": [...]}]`). Only hosts in `WW_SCRAPER_WEBHOOK_HOSTS`
(comma separated) are contacted, over HTTPS, without following redirects, and only
when `WW_SCRAPER_WEBHOOK_SECRET` is set. Each request carries `X-WW-Scraper-Timestamp` and
`X-WW-Scraper-Signature: sha256=HMAC_SHA256(secret, "<timestamp>." + body)`;
`ww_scraper.webhooks.verify()` checks it on the receiving side.

### Scheduling

`ww-scraper schedule <actor> --cron '0 6 * * 1' --input '<json>'` only **prints** a crontab
line and a launchd plist. Installing them is the operator's decision. The schedule and the input are checked first.
`ww-scraper schedule --task py-jobs --cron @daily` schedules a saved task instead; the macros
`@hourly`, `@daily`, `@weekly`, `@monthly` and `@yearly` work in both. Times are the machine's
local time; `--tz Europe/Warsaw` adds a `CRON_TZ` line for cron daemons that read it. The printed command uses the
storage directory in which you scheduled it (`--storage`, `WW_SCRAPER_STORAGE_DIR` or `<workdir>/storage`).

### Tasks

A task is a saved input (and run options such as `timeoutSecs` or `datasetName`) for one
actor, stored in `storage/tasks/<name>.json`:

```bash
ww-scraper task save py-jobs job-postings --input '{"boards": ["lever:<company>"]}' --timeout 600
ww-scraper task list
ww-scraper task run py-jobs --input '{"remoteOnly": true}'   # merged over the saved input
ww-scraper task delete py-jobs
```

### Media sources (v0.1)

| Source     | Access                              | License info       |
|------------|-------------------------------------|--------------------|
| Openverse  | `api.openverse.org` (anonymous)     | yes (CC / PDM)     |
| Wikimedia  | Commons MediaWiki API               | yes (per-file)     |
| Pexels     | `api.pexels.com` (`PEXELS_API_KEY`) | Pexels License     |
| Met Museum | Open Access API (anonymous)         | CC0 (public domain)|

Every adapter implements the same `Source` contract and declares the hosts its assets
may live on (the SSRF allowlist used during verification). New sources are added only
after they pass the compliance checklist in [Security and compliance](#security-and-compliance). Pexels needs `PEXELS_API_KEY` in the
environment; without it that source is skipped, and says so.

### Licensed media search

The core needs only the standard library and `requests`; Pillow is used by media verification.

```python
from ww_scraper import search

for r in search("brutalist concrete architecture", sources=["openverse"], limit=12):
    print(r.title, "-", r.author, f"({r.license})", r.url, f"{r.width}x{r.height}")
```

CLI:

```bash
python3 -m ww_scraper "brutalist concrete architecture" --sources openverse --limit 12 --json
```

Set a contact for the User-Agent (polite crawling):

```bash
export WW_SCRAPER_CONTACT="https://github.com/<you>/ww-scraper"
```

## Security and compliance

- **Pages and files only where robots.txt allows them.** It is read on every run and there is no switch to skip it. The one
  exception are the official APIs `media-collector` asks (Openverse, Wikimedia Commons, Pexels, The Met): they are made for
  programs and have terms of their own, while the robots.txt of such hosts keeps search engines out. The image files they
  name are checked like any page.
- **No evasion, ever.** ww-scraper never uses residential/rotating proxies, never rotates
  identities to dodge rate limits, never solves CAPTCHAs, never bypasses anti-bot
  measures. A source that asks automated clients to stay out (e.g. HTTP 403 "automated
  access blocked") is *skipped*, not worked around.
- **Live verification.** Every returned asset is fetched and checked: HTTP 200, a real
  `image/*` content-type, real decoded dimensions, a byte cap, and a decompression-bomb
  guard. No dead links.
- **Provenance + license on every item.** Author, license, license URL and source page
  travel with each result, and a line of `attribution` to print beside the image. A file whose source
  names no license is not taken. Untrusted text is sanitized; URLs are restricted to http(s).
- **SSRF-safe.** Asset fetches follow a per-source host allowlist, every redirect hop is
  re-checked, and private / loopback / link-local addresses are refused.
- **Personal data masked by default.** E-mail addresses and phone numbers are replaced with
  `[email]` and `[phone]` in every stored item before it is written (`redactPii: true`);
  turning it off is an explicit per-run input. In the [benchmark](#benchmark-ww-scraper-and-three-open-source-crawlers)
  ww-scraper's output held 0 raw addresses, the outputs of the other three held 797 to 1,195.
- **What a page hides is kept apart.** Text that visitors do not see (an order to the machine that reads the page, the
  "Sold out" of a template) is not part of the text; it is stored beside it with the reason, and MCP answers say that it is there.
- **No secrets in the repo.** API keys (e.g. `PEXELS_API_KEY`) are read from the
  environment only.

See [`COMPLIANCE.md`](COMPLIANCE.md) for how each risk criterion - data type (GDPR),
copyright, ToS / robots.txt, server load, and no-evasion - maps to ww-scraper's behavior.

### What ww-scraper deliberately does NOT do

Residential/rotating proxies, identity rotation to defeat rate limits, CAPTCHA solving,
headless-browser anti-bot evasion, ignoring robots.txt (there is no switch for it),
collecting from sources that forbid automated access, multi-tenant hosting, or an
always-on agent endpoint. These are out of scope **by design**: the point is a collector you
can run in the open, that respects the sites it touches. The MCP server is the one agent
surface, and it is opt-in, local (stdio, no port), capped per run, limited by `--allow-host`
when given, and marks everything it returns from pages as untrusted.

Reporting a vulnerability: [`SECURITY.md`](SECURITY.md).

### Known limits

- robots.txt follows RFC 9309 (`ww_scraper/robots.py`): `*` and `$` in paths, longest match
  wins, `Allow` wins a tie, a group naming `ww-scraper` replaces the `*` group. A group is
  selected by exact product token, not by substring. `%2F` in a path is compared as `/`.
- `change-monitor` compares the main content a visitor sees, so a change only in navigation,
  footer, scripts or hidden text is not reported.
- Hidden text is found by the page's own tags and attributes, not by its style sheets: a best effort, not a security
  boundary ([reading.md](docs/reading.md#limits)).
- A page over 5 MiB is not read (`too-large` in `FAILED_REQUESTS`), and of the others at most 500,000 elements are; the
  largest of 2,301 real pages had 15,798. On a page that repeats an address of thousands of characters again and again, the
  last links and images are left without one.
- `feed-reader` reads RSS 2.0, RDF and Atom titles, links, ids, dates and summaries; it
  does not read enclosures or JSON Feed.
- DNS rebinding is closed for crawler, robots.txt and webhook requests: the host is
  resolved once at connect time, every address is validated, the socket goes to that
  IP (Host/SNI unchanged) and the peer is re-checked, on every redirect hop. Those
  sessions ignore `HTTP(S)_PROXY`, because a proxy would resolve names itself. Media files are
  fetched the same way, and only from the hosts their source names.
- Sitemaps are read by a single linear pass over tag boundaries (no XML parser), so
  unusual but valid XML constructs beyond the sitemap vocabulary are ignored.
- PII redaction is a heuristic for e-mail addresses and phone numbers, not a full
  personal-data classifier.
- JavaScript rendering needs Chrome or Chromium on the machine (`WW_SCRAPER_CHROME` points
  at a specific binary). Each page is asked for twice, once to check and once to render, and
  the second time with all that it loads: both count in `requests` and `bytes`.
- A page whose data lies under a path that robots.txt forbids stays without that data. What a
  page loads is checked against every robots.txt the run has read, its own site's among them;
  that of another host, such as a CDN, is asked for only when the browser is led to a page there.
- The browser loads images, films and sound only for a screenshot or a PDF. Browser
  interaction is limited to clicks, scrolls and waits (at most 20 steps); there is
  no typing, no form filling and no caller script. A full-page screenshot is cut at
  16,384 px.
- Concurrency never shortens the interval to a single host, so a one-site crawl is not
  faster with `maxConcurrency`.
- File actors are ordinary Python run with your permissions: run only files you trust.

## More questions

### Is this a way around blocks?

No. A site that disallows a path in robots.txt, answers 403 to automated clients or sits behind anti-bot protection is
skipped. There is no proxy, identity rotation or CAPTCHA feature, and none is planned.

### What does it cost?

Nothing: MIT license, no account, and it runs on your computer. Only the image source Pexels wants a key of its own.

### Can I crawl my own staging server on a private address?

No. `--allow-loopback` opens loopback only, for tests; private, link-local and metadata addresses stay refused, and
there is no switch for them.

### Why is a crawl of one site slow by default?

One request per second per host is the polite default, raised by `Crawl-delay` and by 429 or 503 answers. Lower it with
`minIntervalSecs` only on sites you run or that allow it; concurrency never shortens the interval to a single host.

### Can an AI agent misuse it?

The MCP server gives an agent the same gates as the CLI plus per-run caps and an optional host allowlist, and returns page
text marked as untrusted. See [Use it with an AI agent](#use-it-with-an-ai-agent-mcp).

### Where does my data go?

Into the storage directory you choose (`./storage/` by default). Nothing is uploaded; the local API binds 127.0.0.1 and
needs a token.

### How do I write my own scraper?

`ww-scraper init <name>` writes a working actor in one Python file; edit `run(ctx)` and run it with
`ww-scraper run ./<name>.py`.

## License

MIT. See [`LICENSE`](LICENSE).

<p align="center"><sub>Made by WW</sub></p>
