# Upgrading

## What you can rely on

From 2.0 on, what other programs build on is written down in one file and compared with the code by a test:

- the input and the items of every actor, the options and the record of a run, `FAILED_REQUESTS` and `EXCLUDED`,
- the tools of the MCP server and the protocol versions it speaks, the HTTP endpoints, the commands and their flags,
- the Python functions that programs and your own actors call.

[`docs/contract/2.0.json`](contract/2.0.json) is that file. Within 2.x nothing in it is taken away or narrowed, and no
default changes. New fields, options, actors and tools can come at any time, so read what you know and ignore the rest.

Not part of it: the wording of messages, logs and descriptions, the counters in `stats`, the summary an actor writes to
`OUTPUT`, and what an extraction finds on a page. A better reading of a page is not a break, even when a text changes.

Check it against your own version, before and after an upgrade:

```bash
ww-scraper contract > pinned.json               # before
ww-scraper contract --against pinned.json       # after: what of it does not hold any more; exit 1 if anything
```

What lies on your disk stays readable too. Datasets, runs, queues, monitors, tasks and archives as 1.1 and 2.0 wrote them are in
[`tests/data`](../tests/data), and every later 2.x has to read, export, resume and verify them.

## From 1.1 to 2.0

Every input, option, field, endpoint, command and function of 1.1.0 is still there with its default
(`--against docs/contract/1.1.json` finds nothing). 1.1 itself declared the items of eight of its 21 actors; for the others
that file lists the fields they stored in its tests. These things work in another way:

**If you use the MCP server**

- `call_actor` answers after 45 seconds at the latest. A run that lasts longer goes on, and `get_run` waits for its end.
  `waitSecs` sets another time.
- The run is in `run` of the answer, with `status`, `items`, `problems` and `records` beside it. A run that FAILED is an
  error result.
- Long values are cut to a size a model can take. The answer says so (`cutAt`) and how to get the rest.

**If you use the ready actors**

- `articles`, `events`, `product-catalog`, `job-postings`, `structured-data`, `contact-details` and `screenshot` store nothing of
  pages marked `noindex`. The pages left out are in the `EXCLUDED` record.
- `articles` with `includeText`: `markdown` is the text of the article alone. The headline, the byline and the date have fields of
  their own, and the captions of pictures are gone. `website-content-crawler` and `read-page` give the page with all of them.
- When a page calls another address its original and that one waits in the queue, a crawl reads it next, until it knows what
  the parameters of the site mean. Items can stand in another order than in 1.1, and `/list` and `/list?page=2` are two of them.

**If you render pages in a browser**

- All that a page loads counts in `requests` and `bytes`: scripts, styles, data and frames. Give a run with
  `maxRequests` or `maxBytes` more of them, or leave them out; a page that a budget cuts is not stored, and
  `statusMessage` says so.
- When a redirect that only browsers get, a script, a `<meta refresh>` or a click leads on to another page, the item is that
  page, with its own address (`finalUrl`), status and robots tags. The browser does not go where the crawl may not: then the
  item is the page you asked for, and the log says where it did not go (`stats.renderRefused`).
- What robots.txt forbids a page to load is not loaded, and images are loaded only for a screenshot or a PDF.
- The three seconds that a page gets are seconds of its own clock, which stands still while something is loading. A page comes
  sooner, and what a slow server sends is there.

**If you open exports in a spreadsheet**

- A negative number in a CSV file is a number: the apostrophe in front of it is gone. Text that a spreadsheet would take for
  a formula still gets one, now also in the names of columns and behind a `;`, a tab or a line break inside of a cell.
- CSV, XLSX and HTML have at most 1,000 columns. The fields after them share the column `otherFields`, as JSON; name the
  columns (`--fields`) to get each on its own.

**If you copy, link or receive storage directories**

- A link that leads out of a storage directory is refused, with exit code 2 or HTTP 500 (`storage-refused`). The directory itself
  may be a link, and one that stays inside works too. If you keep a part of it on another disk, link the whole.
- An id of a run is written in small letters, as it always was in records. In capitals it opens nothing.
- A saved token (`WW_SCRAPER_API_TOKEN`, `--token`) loses the blanks and line breaks around it. One with a blank or a letter
  outside of ASCII in it is an error; no client could send it.

**If you use the command line**

- `ww-scraper https://example.com/` reads the page. It was a media search for that text before.
- Ctrl+C, SIGTERM and a closed terminal abort the run: its items are stored and it can be resumed with `--resume`.

**If you use it from Python or write actors**

- `RunAborted` is a `BaseException`, like `KeyboardInterrupt`: `except Exception` does not hold up a stop any more. Where you
  catch it by its name nothing changes.
- `make_session()` and `ctx.session` connect to public addresses only and take no proxy from the environment. For tests on
  this computer there is `make_session(allow_loopback=True)`, and in a run its loopback switch.
- `robots_ok()` says no when robots.txt cannot be read. It said yes before, unlike a crawl.
- `startUrls` without any web address raises `InputError`. A broken address among others is listed in `FAILED_REQUESTS`.
- An exception in the `on_page` of your actor costs the page, not the run, as soon as the actor has managed one page. To end a
  run on purpose, raise after `crawl()` has returned, or call `ctx.request_abort()`. Errors of the disk still end it at once,
  and so does every exception when you use `PoliteCrawler` without a run.

- A resumed run has the items of a run that nobody stopped. An actor of your own gets that when it crawls with
  `ctx.crawler().crawl()` or works through its list with `ctx.pending(values)`; an actor that keeps its place in `use_state()`
  works as before.
- `itemsForNow` in the record of a stopped run says how many items at the end of its dataset are there for now: what only a list
  had said about them, for example. They are taken back when the run goes on, which then stores what it learns. If you read a
  dataset in parts while its run may still be resumed, read up to `itemCount - itemsForNow`. A named dataset (`datasetName`) gets
  them when the run is over. `ctx.for_now()` does the same for an actor of your own.
- `on_page` gets no page marked `noindex`: `doc` is None, `res.excluded` is true, and the address is in the `EXCLUDED` record.
  The crawl goes on to what the page links to. If your actor stores no content of pages, as an audit does, set
  `reads_noindex = True` in its class. A `PoliteCrawler` you use without a run hands such pages over, with `doc.noindex`.
- `maxItems` of a run no longer limits the runs it starts with `ctx.call_actor()`. Give those a limit of their own.
- `maxFailedRatio` in the checks of a run is the share of all addresses asked for, not of the HTML pages, and failures of the
  runs it started count.
- `maxRequests` and `maxBytes` count robots.txt too, one request more for every site. Where you give a run just enough
  requests for its pages, give it one more for each site.
- A host that asks for a pause of more than 30 seconds is not asked again before it is over. Its other addresses are in
  `FAILED_REQUESTS` ("asked for a pause of 3600 s"), and the run can be resumed later. A robots.txt that answers 429 allows
  nothing.
- `ww-scraper mcp --allow-host ""` is an error (exit code 2); it allowed every host.
- `ww-scraper export` of a dataset that does not exist ends with exit code 2, and `schedule` refuses a time or an input that
  cannot work, before it prints anything.

**If you compare results over time**

- `product-catalog`, `articles`, `events` and `job-postings` also store what a page lists, so they can give more items than
  before. `product-catalog` keeps products of two shops apart even when they share a number.
- Addresses in records have the spelling a browser uses: `xn--...` for a host with other letters, no default port, `..`
  resolved.
- Pages are read into the tree a browser builds. On pages with open or misplaced tags the text can differ from 1.1, so a
  `change-monitor` may list such a page once as changed, or as new and removed when its address is spelled in another way.
- The text leaves out what only helps to get around on a page: the `¶` behind headings and paragraphs, a table of contents
  that says the headings again, "[edit]" and the list of languages of a wiki, images with `alt=""`.
- `markdown` is chosen by new rules ([`bench/content`](../bench/content/README.md)). More pages keep all of their text, such
  as those of site builders and forums, and more is left out that is not the content: customer reviews, a box about the
  author, share bars, legal notes, other articles behind the one the page is about. `"wholePage": true` stores everything a
  page says. A `change-monitor` can list a page once as changed for this reason.
- `markdown` holds what the page shows, and what a visitor can open: tabs, accordions, "read more". What it hides from its
  visitors is in `hiddenText` beside it; join the two if you want all of it, as in 1.1. A `change-monitor` lists a page with
  such parts once as changed.
- `NaN` and infinite numbers in the data of a page are `null`.
- A run in which no host answered ends FAILED (since 1.2), and a run whose process is gone ends ABORTED instead of staying
  RUNNING.
