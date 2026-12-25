# Changelog

## 2.0.0 (2026-12-25)

An agent can read a page, quote it and be checked on the quote; and what the package promises to other programs is
written down and tested. What changes for you: [`docs/upgrading.md`](docs/upgrading.md). The version published before it is
1.1.0: 1.2.0, 1.3.0 and 1.4.0 below were steps on the way, had no release of their own and come with this one.

### New

- The MCP server is built anew. `read_page` gives an agent one page in parts, `check_quotes` says whether a sentence is
  really on it, `abort_run` and `get_record` are new too. Answers have a size a model can take: long values are cut, and
  the answer says where and how to get the rest. Before, one item over 200,000 characters came back as no items at all.
- The MCP server speaks 2026-07-28 (no session; a run that lasts becomes a task; progress and cancelling)
  and the four versions before it, at the same time. Its messages were checked against the official schemas, and the client of
  the official Python SDK was used against it, with the handshake of the older versions and without one.
- New command `ww-scraper read <url>`: the text of one page on stdout, or its outline, one section or the passages about
  some words, and `--quote "..."` tells whether a text is really there. An address alone does the same.
- `ww_scraper.reading` reads any stored page in parts: outline, one section, the passages that speak
  of a question. Every part has its place in the text, the SHA-256 of that text and a link that opens
  the page at the words. `check()` says whether a quote is really on the page, and shows the closest words when it is not;
  a quote that stands only in text the page hides from its visitors is not on it, and the answer says so. A quote that
  begins or ends inside a word or a number is none ("refundable" of "non-refundable", "You can" of "You can't"), and with one
  that is only a part of a sentence comes the whole of it.
- What the content of a page is gets decided anew, by how much there is to read in each part of it: a block called "comments"
  or "widget" is furniture only while it does not hold the page itself. Measured on 2,008 real pages of seven kinds whose
  content people have marked: F1 0.865 on the pages the rules were made with (1.1.0: 0.794) and 0.891 on 511 pages nobody had
  looked at (1.1.0: 0.828; trafilatura 0.833, the best tool of that set 0.893). Pages of site builders, forums, listings and
  shops gain most. All of it, and how to repeat it: [`bench/content`](bench/content/README.md).
- The text of an article alone, without the headline, the byline, the date and the captions of pictures: in `articles` with
  `includeText`, and in Python as `parse_html(..., article=True).article`. Its F1 is 0.955 on the 257 articles among those
  511 pages. On the 181 news articles and blog posts of another public set it is 0.968; trafilatura 2.0.0 has 0.958 there and
  the best tools 0.970. Some of these 181 were read while the rules were made.
- Pages that a server sends in parts are read whole. React and Next.js send a loading message first and the text later, hidden
  at the end of the page, with a line of script that puts it in its place; the parts are put there without running anything.
  Of such a page 1.1.0 stored "Loading ...".
- `wholePage` in `website-content-crawler` and `read-page`, `--whole-page` in `ww-scraper read` and `wholePage` in the MCP
  tools `read_page` and `check_quotes` give the whole page instead, with its menus, comments and customer reviews.
- `everyAddress` in every actor that follows links: the crawl reads also the addresses it would take for copies of a page it
  has. The log names what it was that made them copies (`?sort=... changes nothing in a page`), also when a later page
  shows the opposite. One thing a crawl cannot know without it: a value that does change the page, when three others that
  changed nothing came before it.
- New actor `read-page`: the text of the given pages, without following links. HTML becomes Markdown,
  text files, JSON, XML and feeds stay as they are. Text a page hides from its visitors is kept apart in `hiddenText`
  with the reason (`display: none`, off the screen, ...), and characters no reader sees are taken out. The page's own
  tags are read for this, not its style sheets.
- A run that was stopped, killed or cut off goes on as the same run (`--resume`): in the end it has the items and the
  `OUTPUT` of a run that nobody stopped, none twice and none missing. The tests stop 21 actors at every single write to the
  disk. Pages that failed for a reason that may pass are asked again, a pipeline and a lead list go on with the runs they had
  started, and budgets, `maxItems`, statistics and failures count over all parts. A run that is stopped stores what it knows by
  then, and when it goes on it takes back what more pages may change: `itemsForNow` in its record. Before, `sitemap`,
  `contact-details` and others stored their first items again, and a run killed at the wrong moment lost what a page had linked
  to. Also in 1.1.0.
- For your own actors: `ctx.pending(values)` works through a list and knows after a resume what is done; `ctx.note(data)` and
  `ctx.notes()`, `ctx.counts(...)` and `ctx.first_time(key)` keep what was learned about a page together with the mark that
  the page is done; `ctx.for_now()` is for what a stopped run stores until it goes on; `ctx.stored` is the number of items of the
  whole run.
- New command `ww-scraper contract`: everything other programs build on - actors with their input and items, run records, MCP
  tools, HTTP endpoints, commands, Python names - as one JSON file. `--against FILE` names every change that could break such
  a program. The files of 1.1 and 2.0 are in [`docs/contract`](docs/contract), and a test holds every later 2.x to the latter.
- Pages are read into the tree a browser builds from them, by the rules of the HTML standard for tags
  that are left open, closed in the wrong order or put where they do not belong. On 1,733 parser
  tests of web-platform-tests the tree is the same in 1,704 ([`measurements/html-tree`](measurements/html-tree/README.md)),
  and 8,000 random broken pages are compared with Chrome in the test suite. Before, text could leave the
  element that hides it, and text in a table, a list or a page-wide form could get lost.
- A page is read the same in every version of Python. Telling tags from text was left to the parser that comes with Python,
  and what that makes of a page depends on its patch release; the package has its own now.
- One pace per host for the whole process: runs that read the same site at the same time (API, MCP,
  schedules, pipelines) share its interval, and a pause asked for with HTTP 429 or 503 holds all of them.
- Every actor describes the items it stores, field by field, and every item is checked against that before it is
  stored. Eight of them did before. `ww-scraper actors NAME` shows it, with the input; so do the API and `describe_actor`.
  With all else that is new, a sitemap of 100,000 addresses takes 1.9 s of CPU time, 1.4 s before.
- Every item of `media-collector` has a line of `attribution`, ready to print beside the image: title, author, source and
  license, as Creative Commons asks for them. A file whose source gives no license is not taken.

### Changed

- What a host asks for holds for every request, whoever sends it: pages, robots.txt, files, media APIs and what your own actor
  asks for through `ctx.session`. A pause (`Retry-After`) of up to 30 seconds is waited for. After a longer one nothing more
  goes to that host until it is over: the run goes on with other hosts and says how many addresses it left out, and a resumed
  run asks for them. Before, the page was given up and the next address of the same host was asked at once.
- What a page marked `noindex` says is not stored, by whichever actor: `articles`, `events`, `product-catalog`, `job-postings`,
  `structured-data`, `contact-details` and `screenshot` did store it, against what COMPLIANCE.md promises. The mark counts in
  the page as served, after its scripts and in the header; pages left out are in `EXCLUDED`. `seo-audit`, `link-checker`,
  `usage-rights` and `read-page` get such pages, for the reasons given there. Also in 1.1.0.
- A page in a browser (`render`) obeys every rule of the crawl. Before a redirect that only browsers get, a script, a `<meta
  refresh>` or a click leads on to another page, that page has to pass robots.txt, the host list and the guard against private
  addresses, and waits for its turn; what a page loads obeys each robots.txt the run has read. The browser did enter pages that
  robots.txt forbids, and their text was stored under the address of the page before. Now the item is the page it was led to,
  with its own address, status and `noindex`, or the page asked for when it may not go there (`stats.renderRefused`, and the
  log says where). Also in 1.1.0.
- All that a page loads in a browser counts in `maxRequests` and `maxBytes`, and a budget ends in the middle of a page: four
  pages with 200 images each made 812 requests with `maxRequests: 5`. A page that is cut is not stored, and a resumed run opens
  it again.
- robots.txt that answers "not now" (408, 425, 429) is asked again like one that answers 5xx, and allows nothing while it
  stays that way; it was taken for "there is none". 451 is read like 401 and 403.
- A time limit, an abort, Ctrl+C and a cancelled MCP call reach a run in the middle of a page. A page of 5 MB can take
  ten seconds to read, and each of them waited for its end. Also in 1.1.0.
- Lists keep the numbers the page gives them (`start`, `value`, `reversed`), and what stands in an item or a quote - code with
  its indentation, another list, a table - stands in its place in the Markdown.
- `requests` and `bytes` count every request that goes out, robots.txt and its redirects included, so `maxRequests` and
  `maxBytes` hold for all of them. A page that has been started is finished.
- MCP: `call_actor` answers after 45 seconds at the latest, with the run id when the run goes on
  (`waitSecs` changes that); a run that FAILED is an error result with its reasons; the run is in `run`, with `status`,
  `items`, `problems` and `records` beside it. At most 4 runs go on at once (`--max-runs`).
- Ctrl+C, SIGTERM and a closed terminal stop a run as an abort does: what it has is stored, and it can be
  resumed. A second one ends the process at once. `serve` settles its runs before it ends, and no browser is left behind.
- A run whose process is gone (closed terminal, crash, power cut) no longer stays RUNNING for ever: the next one who
  reads it finds it ABORTED, with what it had collected, and can resume it. Two processes can no longer
  work on one run at the same time.
- A stopped run no longer waits for its turn or for the next attempt, and the page it was about to read goes back to the
  queue. `RunAborted` is no longer an `Exception`, so an actor that goes on after errors does not go on after a stop.
- Addresses have one spelling in records, queues and requests, the one a browser uses: the host in ASCII
  (`xn--...`), no default port, `..` and line breaks resolved. A `change-monitor` of a site that writes its addresses in
  another way lists those pages once as new and once as removed.
- `startUrls` without any web address is an input error. One broken address among others is listed as failed.
- Text that a page hides from its visitors ("Sold out" in the template of a product that is in stock, sample reviews, orders
  to the machine that reads it) is no longer part of `markdown` in `website-content-crawler` and `articles`: it is in
  `hiddenText`, with the reason in `hiddenBy`. On 79 pages of live shops 34 had such text in their main content.
  `change-monitor` compares what a page shows. What a visitor can open stays in the text: tabs, accordions, the answers of an
  FAQ, "read more"; `foldedChars` counts it. A page that is hidden as a whole until its script has run is read, and marked
  `shownByScript`.
- The text of a page leaves out what only helps to get around on it: the sign behind headings and paragraphs of a
  documentation (`¶`, `#`), a table of contents that says the headings again, "[edit]", the list of languages and the
  categories of a wiki, and images that only decorate (`alt=""`). A heading that links to itself is a heading, and the number
  of a note is `[[1]](#cite_note-1)` instead of the whole address. An article of Wikipedia got 27% shorter, 91 pages of live
  shops 10%, and none of them lost a heading.
- `articles` with `includeText` stores the text of the article alone. It was the content of the page, with the headline, the
  byline and the captions; a page with several articles still gives that, and so do `website-content-crawler` and `read-page`.
- The text of a page leaves out more of what is not its content: customer reviews, a box about the author (a byline stays),
  bars to share it, the word "Advertisement" over an ad, legal notes, words that only a screen reader says, other articles
  behind the one a page is about, and what a page says a second time for another kind of screen. `wholePage` brings all of it
  back.
- One page an actor cannot handle costs this page and not the run: it is listed in `FAILED_REQUESTS`, with the traceback in
  the log. An actor that manages no page at all still ends the run as FAILED, after three pages at the latest,
  and a resumed run reads them again. This holds for your own actors too.
- A full disk, or a storage directory that cannot be written, is told in one sentence with its name: by the command line (exit
  code 2), by the MCP tools and by the API (HTTP 500, `storage-refused`). A run that meets it ends FAILED with the reason,
  keeps what it had stored and still calls its webhooks. Before, that was a traceback, a run that stayed RUNNING, or a
  connection the API closed without an answer. It answers every other error nobody expected with HTTP 500 too.
- Products, articles, events and job offers are found wherever a page puts them: in an `ItemList`, a blog or a calendar, as
  the main entity of the page, in an `@graph` that is one object, with types written as addresses. What a page only lists
  waits until the crawl is over, because the page of the thing itself says more about it; if that page was not read, the item
  from the list is stored (`OUTPUT.onlyInLists`). 2,000 objects of a page are read instead of 100, and what is beyond is
  counted.
- `product-catalog` removes duplicates within one shop: two shops may give different products the same number. The sizes of a
  product that all carry the number of the whole product are kept apart. Vehicles and food supplements count as products.
- `events` reads festivals, hackathons, series and course dates as well, and leaves an event out as past only when its date
  says so. `articles` does the same with `publishedAfter`, and counts articles without a date (`OUTPUT.skippedUndated`). Both
  read `15.01.2027`, `January 15, 2027` and `Fri, 15 Jan 2027`, and list a date that is not ISO 8601 as an issue.
- Checks of a run count the failures of the runs it started, and `maxFailedRatio` is the share of all addresses asked
  for. A pipeline whose last step failed on every page passed, and one broken feed of six was a ratio of 1.
- `maxItems` counts the items of the run itself: a pipeline with `maxItems: 10` no longer cuts the steps in between to 10
  addresses. A step takes `maxUrls` addresses (100 unless you say more), and the run says how many it left out. A field in
  `urlsFrom` that no item has is an error.
- `watchName` and `monitorName` remember what was stored and nothing else, so what a limit left out comes in the next run,
  and two runs with one name keep what both have seen.
- `job-postings`: the key of an offer from a careers page holds its address, because some sites give all their offers one
  identifier. A watch list of 1.x is recognised.
- What a limit leaves out is said: links beyond `maxLinks`, feeds beyond `maxFeeds`, offers and addresses beyond theirs.
- Masking tells telephone numbers from what only looks like them: dates, prices, EAN codes and most article numbers stay as
  they are, and numbers written with dots, slashes or a country code in brackets are masked.
- `media-collector` downloads an image for its live check only when the robots.txt of that host allows it. The official APIs
  it asks have terms of their own. An item is stored as soon as it has passed the check.
- A media source that gives nothing says why, in the log, in `OUTPUT` and on the command line: how many files were not taken
  and for which reason, and an API that answers "too busy" with status 200, as Wikimedia Commons does, is a failed source
  instead of an empty one. The images of The Met moved to another host of the museum and none was found any more; a source may
  now use every host of its own domain. A file whose server breaks off, or an odd record, costs only itself.
- A replay finds the pages that only a page marked `noindex`, or one the run's purpose rules out, links to.
- An archive keeps what earlier runs left for a run: the snapshot of a `change-monitor`, which can be replayed now, and the
  postings a `watchName` knew. A replay starts from that copy, so it finds the same changes and the same new postings; before,
  every posting was new. The archive of a run that was stopped and went on is replayed whole. An actor that cannot be
  replayed is not started when a `pipeline` in a replay calls it.
- `schedule` checks the times and the input before it prints anything: `99 99 * * *`, the 31st of February and an input the
  actor would refuse were printed as if they were fine. launchd gets the very times of the cron line, names of days and
  months, ranges and steps included. A secret in the input is not printed.
- `security-headers` counts a header as browsers do. One that is sent twice, by the server and by the program behind it, cost
  points; every Content-Security-Policy holds, and `frame-ancestors *` protects nothing.
- `seo-audit` gives points to pages only: a PDF or a page too large to read is listed as a failure. A site that answers every
  address with a page has no sitemap and no llms.txt.
- `sitemap` names the sites without a sitemap, and a sitemap that robots.txt names and that is not there is a failure.
  `link-checker` checks the start pages before their links. `llms-txt` writes no draft for a site without a readable page.
- `ww-scraper export` and `DatasetLoader` say that there is no dataset of a name; a typo read as an empty one.
- The version of a ready actor (`actVersion` in a run record) is the version of the package. Nine of them had a number of
  their own that stayed the same when they changed.
- Every session, also `ctx.session` in your own actor, connects to public addresses only and takes no proxy from the
  environment. `robots_ok()` says no when robots.txt cannot be read, as a crawl does.
- An answer nobody reads (a redirect, a missing robots.txt, a file of another type, an error that is tried again) no longer
  costs the site a new connection for the next request. Building the tree of a browser and keeping the order of the pages
  cost no time against 1.1: [`bench/compare/versions.py`](bench/compare/versions.py) runs both by turns.

### Security

- robots.txt was asked about the address as a page wrote it, and the HTTP library sent a tidied one: a link to
  `/public/../private` was fetched although `/private` is forbidden. Both now see the same address. Also in 1.1.0.
- robots.txt is asked about the path as a page writes it and as a server reads it: `/a/..%2fprivate`, `//private` and
  `/a/..;/private` led past a rule for `/private`. All rules of a file count, not only its first 5,000 per group and 50,000
  lines; a crawler may be named with its version (`ww-scraper/2.0`); a byte order mark or UTF-16 no longer hides the first
  group; only `Allow` and `Disallow` end a list of names; `%2A` and `%24` are letters of a path. Also in 1.1.0.
- `--allow-host` of the MCP server: the robots.txt of an allowed host could send the run to any other one, `media-collector`
  did not know the list, and an empty name, such as a shell variable that is not set, allowed every host. It is an error now.
  Also in 1.1.0.
- An answer whose headers do not end, before the body or behind it, or whose compressed body holds nothing, was read without a
  limit, and so was the answer of a media API. DNS, connecting and TLS know the time limit of a run. Also in 1.1.0.
- An answer with 100 headers or a line of more than 64 KB among them, which Python does not read, was asked for four times and
  then called a network error. It is asked for once now, and the reason says what it was. Also in 1.1.0.
- A cookie goes back to the host that set it and, when it says so, to the hosts below that one: not to all of `co.uk` or
  `github.io`. One with a control character in it is not sent back, and a host can set 100 of them. Also in 1.1.0.
- The pace of a host is one, however links write its name (`a.test.`, `0x5db8d822`): each spelling had its own. Also in 1.1.0.
- The body of a redirect was read to its end, whatever its size, past `maxBytes` and every time limit. Also in 1.1.0.
- A server that sends its headers, a page or robots.txt a byte at a time held a run far beyond its limits. One answer now has
  one deadline, and a stop reaches a read that is under way. Also in 1.1.0.
- Several regular expressions needed quadratic or exponential time on text made for it, so one
  hostile page could hold up a run for hours. A test now times every pattern of the package.
- What a page costs, in time, in memory and in characters written, stays in proportion to its length, whatever stands in it. A
  page of 218 KB, short links under a base address of 8 KB, became 111 MB of Markdown and took 720 MB of memory. At most
  500,000 elements of a page are read; the largest of 2,301 real pages had 15,798. Such pages were looked for with more than
  29,000 random mixtures of tags, and the tests try some of them each time. Also in 1.1.0.
- A browser went on after its run was stopped. Now it does not; pages that are too large or cannot be decoded count for
  `maxBytes` as well.
- Chrome connected to four hosts of its maker on every render, whatever its flags said. The proxy connects only to hosts that
  a page asked for. Also in 1.1.0.
- What a page wrote (addresses, titles, reasons) can no longer steer the terminal: not in tables and messages, not in the JSON
  that commands print, and not in an export without `--out`. A file or a pipe gets every character as it is.
- A storage directory can come from somebody else, unpacked from a mail or copied from another computer. A link in it that leads
  out of it is refused everywhere: it showed and changed files of the reader through exports, the API, the MCP server, reports
  and replays. A file counts as the record of the run its name says, so a planted one cannot settle, purge or report another,
  and the media type of a stored record no longer writes headers of its own into the answer of the API. Also in 1.1.0.
- A run id has one spelling. In capitals it passed for the name of a storage of your own, and on a disk that does not tell
  capitals from small letters, as on most Macs, it opened the files of a run that was still going. Also in 1.1.0.
- A CSV file could hold formulas in the names of its columns, which a page can choose, and in a text behind a `;`, a tab or a line
  break, where a spreadsheet whose list separator is `;` begins a new cell. Also in 1.1.0.
- MCP: characters that no reader sees (tag characters, direction overrides) are taken out of items and records too, as in
  `read_page`, and the hint says how many. The addresses in `problems` and the names of sections in an error are marked as text
  a website can have written.
- `serve`: a token of blanks is none, so a random one is made; the blank itself was the token, and it could not be sent. A client
  that says nothing for 30 seconds is let go; each one held a thread and a file for good. Also in 1.1.0.
- `verify` finds a file that was added to a run also when the record of the run is not there.
- A robots.txt that was cut off is no permission.

### Fixed

- A negative number in a CSV export is a number again; it had an apostrophe in front of it, like a formula. Also in 1.1.0.
- A page that names its own fields could make a table of 145 MB from a dataset of 580 KB, and one with deeply nested data a JSON
  export of 147 MB from 241 KB. A table has 1,000 columns at most, unless you name them with `fields`; what is left shares the
  column `otherFields`, as JSON. An item nested deeper than 20 levels stands in one line. Also in 1.1.0.
- A saved task whose actor is not there (a file of your own that was not loaded, a package that was removed) ended with a
  traceback, and so did the list of all runs when one record was damaged. Also in 1.1.0.
- A number above the line was glued to the one before it: `10<sup>6</sup>` was written as 106 and a price of `19<sup>99</sup>`
  zł as 1999, in the text and, for shops that mark up their prices in the page, in `product-catalog` too. Now it is `10⁶` and
  19.99, and the number of a note is `life¹` instead of `life1`. Also in 1.1.0.
- Rendering waited in vain for pages that go on to another one by a script, keep a request open (long polling, streams of
  events) or show an alert: after 60 seconds they were given up and the HTML without scripts was taken. They take a second or
  two now, and a request that does not end is broken off after ten. A script that runs on for ever costs the page only what
  comes after it. Also in 1.1.0.
- What a page loads only when it comes into view (lists that grow, images, counters) was missing in rendered pages, the lower
  images of a full-page screenshot too, and a page that prints itself gave no PDF. A page that a script says is another one
  (`outerHTML`) is read as it is. Also in 1.1.0.
- A rendered page comes a quarter sooner: nothing is loaded that nobody looks at, and a page that needs more time gets it
  without being opened again.
- `sitemap` read the addresses of photos in place of those of the pages when a sitemap names both; one damaged `.xml.gz` ended
  the run for all sites; a sitemap in UTF-16 or ISO-8859-2, or compressed in several parts, was read in part or not at all.
  Also in 1.1.0.
- Pages could be taken for copies of each other because of their canonical address: `/product?id=7` that names `/product` as
  its own was not read, and an address learned on a blog dropped pages of the shop. The content has to agree as well now:
  the first pages of a site that call another address their original are compared with it, and what that shows about
  `?view=print`, `?sort=price` or a slash at the end spares the site the requests for the rest of its copies. Two pages that
  were read and differ take back whatever would make them one, and a page that was read before all this was known is not
  stored once more. `maxPages` does not count the addresses that lead to a page the crawl had. Also in 1.1.0.
- A page was missing when its print view came first and says `noindex`, or that its links are not to be followed: the crawl
  took the page itself for a copy of what it had just left out. Also in 1.1.0.
- `articles` stored one article of a blog page that carries one canonical address for all of them. Also in 1.1.0.
- `product-catalog`: a price range written as a list with one `AggregateOffer` was lost, `0,125` was 125, and an average
  rating of `4,667` is 4.667. Also in 1.1.0.
- `extract` read 3.129 in the data of a page as 3129 when the page writes its decimals with a comma, and gave a product
  without a price the price of the product beside it. When it refuses an example because a number is not on the page, it
  names the number and the page, and says that a page filled in by scripts has to be rendered.
- `ww-scraper schedule --task` looked for the task in `--storage` or `WW_SCRAPER_STORAGE_DIR` and printed a command that
  looked for it elsewhere. An input written on several lines broke the crontab line, two schedules of one actor had one
  launchd label, and a line break in the name of a folder began a job of its own. Also in 1.1.0.
- `llms-txt` took a link to `/wiki/Mercury_(planet)` for no link, and the drafts of two sites on one host wrote over each
  other. `places` counted what `maxItems` had left out. Also in 1.1.0.
- `feed-reader` damaged the letters of feeds in ISO-8859-2 or Windows-1250. `package-info` took the version a registry lists
  first for the newest one, and gave no date for npm packages with capitals in their name. `link-checker` followed the links
  of a page that says `nofollow`. Also in 1.1.0.
- With several workers, pages that a budget had paid for were not stored. A run whose budget was used up could go on past its
  time limit. A run aborted while it waited for its turn sent no webhook.
- A write that was cut off by a crash or a full disk cost the item, or the request, that was stored after it, and when the cut
  was inside a letter like `ż`, the whole dataset or queue could not be read any more. It costs only itself now. Also in
  1.1.0.
- With Python up to 3.12 a link like `/list?a=1&section=2` led to `/list?a=1§ion=2`: names of parameters that begin like a
  character of HTML (`copy`, `current`, `note`, `region`, `section`, `timestamp`, ...) were damaged. Also in 1.1.0.
- On a computer whose list of trusted certificates is missing, every https page failed with "internal error: OSError". The
  reason is named now, and `ww-scraper doctor` looks for that list. Also in 1.1.0.
- A character reference with more digits than Python reads (`&#111...;`, over 4,300 of them) ended the text of a page there.
  Also in 1.1.0.
- One broken address on a page, in a sitemap, a feed or a redirect ended a whole run of `link-checker`, `sitemap` and others.
- One page with a value of another type than usual in its data (a tax number as a number, a currency in a list, a title
  beside its language) ended a whole run of `contact-details`, `product-catalog`, `articles` or `job-postings`. Such values
  are read now. Also in 1.1.0.
- XHTML is read by its own rules in every actor, so `<script/>` and `<div/>` end where they stand. Before, one of them could
  swallow the rest of the page.
- `articles` and `events` did not list pages that answered with an HTTP error in `FAILED_REQUESTS`.
- A redirect to an address with letters like `ż` led to a wrong page.
- Relative addresses in structured data (`articles`, `events`, `job-postings`), sitemaps, feeds and the `Sitemap:` lines of
  robots.txt were lost.
- JSON-LD over 200,000 characters was dropped without a word; a product with hundreds of variants has that. It is 2,000,000
  now.
- What a formula in MathML does not draw (the TeX note beside it, phantoms) and the text of icons in SVG no longer
  appear in the text, the headings and the names of links.
- Markdown: a link around a whole card is one link instead of a broken one over several paragraphs, the space in `<b>Price:
  </b>12` is kept, formulas in MathML are written as `x = (a + b)/2`, and every caption of a table stays. Code that shows a
  Markdown fence ended the code block early, and the lines after it could be taken for headings.
- Code in elements nested more than 160 deep could end up in the text of a page, and text in
  tables nested that deep was lost.
- `NaN`, a number too large for a float or half of an emoji in the data of one page (JSON-LD, data in
  scripts, APIs) lost that page or made the whole export unreadable for other parsers. They become `null` and U+FFFD.
- Of an attribute given twice the last one counted; the first one does, as in browsers.
- An id that ends in a line break was accepted as a dataset, key or run id.
- Dates in an RSS export are read the same in every version of Python, and a number that is no date no longer ends the export.
- `places`: an answer without elements is a failed run with its reason; it looked like an area without places.
- `serve` with a token of your own did not print its address at once into a pipe, and output to a file or a pipe
  is UTF-8 whatever the locale says.
- The archive of 1.4.0 kept personal data in header values and notes and tokens in relative addresses, and missed some of the
  places where a page can say `noindex`. Now they are masked like the rest, and `noindex` counts wherever it stands.
- Pages that name their encoding only in an XML declaration are decoded with it.

## 1.4.0 (2026-12-23)

A run can keep the pages it read, be done again from them without the network, and be checked
later. How it works and what it does not prove: [`docs/archive.md`](docs/archive.md).

- Run option `archive` (CLI `--archive`, API, tasks): every response goes into a WARC 1.1 file (ISO 28500), with
  errors, robots.txt as read and rendered pages. Off by default, because pages as served are not
  masked. Bodies of pages the run's `purpose` rules out, bodies of `noindex` pages and cookie
  values are not kept. At 1 GB (`--archive-max-mb`), or when the disk is almost full, the run goes on and the
  archive is marked incomplete.
- `ww-scraper replay <run-id>` runs the same actor on the archived pages and compares the items. No
  connection is opened: an address that is not in the archive fails and is counted. With `--input` a
  corrected recipe or setting is tried on the same pages, and the site is not asked again.
- `ww-scraper verify <run-id>` checks the SHA-256 of the archive and of the results against the
  manifest, and the manifest against a root hash kept elsewhere (`--root`).
- `ww-scraper purge --archives` deletes only archives and replays and keeps the results.
- Parallel crawls give the same items in the same order as a crawl with one worker. Before, two pages
  fetched at the same time were taken in the order they arrived, so the duplicate check could keep a
  different one of them in every run.
- Fixed: a connection that broke in the middle of a page ended the whole run as FAILED. The page is now asked for
  again and, if that does not help, listed in `FAILED_REQUESTS`. The same for a body that cannot be decompressed.

## 1.3.0 (2026-12-23)

Any field from any site, by example. How a value is found and when it is refused:
[`docs/extract.md`](docs/extract.md).

- New actor `extract`: copy the values you see on one or two pages, get the same fields from the
  others. No selectors, no model. The learner records every independent way that leads to a value
  (JSON-LD and other data, names, labels, the heading, the title) and reads them all on a new page. When they
  do not agree the field is null and `issues` quotes both sides.
- The recipe is plain JSON. `recipeName` keeps it for later runs. A run reports ways that stopped
  working and proposes a recipe learned again from the pages it read (`RECIPE_PROPOSED`); it never swaps one in by itself.
- [`bench/learn`](bench/learn/README.md): generated shop and article pages in 19 layouts, 13 of them held out, with
  the generator committed before the learner. Wrong and missing values are counted apart, for ww-scraper,
  AutoScraper and Scrapling, and on live shops against the shop's own product data: 87 of 88 values right, none wrong,
  one missing, at the 5 of 22 shops that let themselves be read.
- Fixed in the signals of 1.2.0: a denial could be lost behind a page with more than 40 statements; a charset label
  that names a Python-only codec (`unicode_escape`) is now ignored, as browsers do; one malformed path
  no longer discards the whole of `tdmrep.json`; and signals that cannot be read cost the page, not the run.

## 1.2.0 (2026-12-23)

A run can now say what its content is for, and pages whose publisher ruled that use out
stay out of it. The signals, their precedence and the limits: [`docs/usage-signals.md`](docs/usage-signals.md).

- `ww_scraper/usage.py` reads `Content-Usage` (IETF aipref drafts) and `Content-Signal` from
  robots.txt and HTTP headers, TDMRep from `/.well-known/tdmrep.json`, headers and meta, `noai`,
  and robots.txt groups that disallow known AI crawlers by name. The answer per use (AI
  training, AI input, search, text and data mining) is `allowed`, `disallowed` or `unknown`,
  with the statements behind it. Silence is `unknown`, never `allowed`. RSL and other licence
  links are recorded and permit nothing.
- Run option `purpose` (`search`, `ai-input`, `ai-train`, `tdm`), for every actor that reads pages, in the
  CLI (`--purpose`), API, tasks and Python. The check sits in the crawler: the body of an excluded page
  is dropped before any actor, dataset, named dataset or called run can see it, and before a
  browser is started. Excluded pages are listed with their evidence in the run's `EXCLUDED`
  record. `requireSignal` also leaves out pages that publish no permitting signal. The option
  is refused by `media-collector`, which does not go through the crawler.
- New actor `usage-rights`: the same reading as a report, without storing page content.
- `website-content-crawler` items carry `usage`, so a dataset keeps the signals of its day.
- A run in which no host answered at all ends FAILED ("no host answered"). It used to end
  SUCCEEDED with an empty dataset. A run that stored nothing says why in its status message.
- Fixed: `X-Robots-Tag: max-image-preview:none` was read as `none` and dropped the page.
  Directives are now whole tokens, and one addressed to another bot (`googlebot: noindex`)
  no longer counts for ww-scraper. `change-monitor` and `llms-txt` now honour the header too.
- Fixed: pages that declare their charset only in `<meta>` (windows-1250, iso-8859-2) were
  decoded as UTF-8, which replaced their accented letters. Order: byte order mark, HTTP header, meta.
- Fixed: the browser's stderr pipe is closed after a render.
- `ww-scraper --version`.

## 1.1.0 (2026-12-12)

The library code is unchanged from 1.0.0; only the version string differs. This release
refreshes the benchmark evidence and adds a check that keeps it from going stale.

- All four benchmarks re-run on 2026-12-12 on an Apple M2 with Scrapy 2.20.0, trafilatura
  2.4.0, crawl4ai 0.9.6 (Playwright 1.66.0) and Crawlee 3.18.3 (was 3.18.2). Counts are the
  same as in 1.0.0: ww-scraper 201 page downloads for 200 pages, Scrapy 1,195, trafilatura
  1,564, crawl4ai 996; 0 disallowed pages fetched by ww-scraper; the redirect to
  `169.254.169.254` refused before connecting; 0 raw e-mail addresses in its output. Wall
  times in `bench/compare` come from a quiet laptop (1-minute load average about 2), median
  of 3: ww-scraper 1.07 s, Scrapy 3.33 s, trafilatura 31.46 s, crawl4ai 106.17 s (1.0.0:
  1.20, 3.47, 28.73 and 80.10 s). crawl4ai's row comes from a quiet run earlier the same
  day with the same versions; `provenance` in results.json records which run each tool
  comes from. A first run that day on a busy laptop gave ww-scraper and Scrapy about 3
  times these times and was replaced before the release. Peak memory: ww-scraper 36 MB, Scrapy 82 MB.
- `bench/crawl` (500 pages, ww-scraper and Crawlee): 508 against 2,500 page downloads, 1.67 s
  against 7.58 s, 35 MB against 387 MB. `bench/extract`: 450 of 450 products and every
  field right on 350 pages. `bench/safety`: same outcomes as 2026-11-12.
- Every `bench/*/results.json` now carries a top-level `date`; the extract, crawl and
  safety scripts write it themselves.
- `bench/freshness.py` (standard library only) prints the date and age of each benchmark
  and exits 1 if any is missing or older than `--max-age-days` (default 90). The workflow
  `bench-freshness.yml` runs it every Monday and on demand, with read-only permissions and
  actions pinned by commit SHA, so a stale benchmark turns its badge red.
- 526 offline tests (6 new for the freshness check).
- README: "What's new" with a dated comparison against 1.0.0 right under the badges.

## 1.0.0 (2026-11-28)

- README: evidence at a glance, a 60-second quickstart with a SHA256 check, system and MCP
  diagrams, and a four-tool benchmark on one local 200-page site
  ([`bench/compare`](bench/compare/README.md): raw results, configs and hardware recorded).
- Main content leaves out page furniture. A block named or marked as a sidebar, widget,
  cookie or consent bar, newsletter box, comment thread, related posts, breadcrumbs, pager,
  ad or navigation (class or id, as a whole token or its first or last part; ARIA roles
  `navigation`, `banner`, `contentinfo`, `complementary` and others) is not in the Markdown.
  A block named `menu` goes only when it is mostly links, so a restaurant's menu stays. On
  pages with no `<main>` or `<article>`, lists of four or more items that are each one bare
  link go too. A named block that holds the page's `h1` or more than half of the text is
  kept, so a theme wrapper such as `content-sidebar-wrap` cannot take the article with it.
  [`measurements/main-content`](measurements/main-content/README.md): on 225 generated pages
  in nine layouts, precision went from 91.5% to 99.9% and boilerplate from 50.2 to 0.3 words
  per page, recall stayed 100% (trafilatura 2.4.0 on the same pages: 99.6%, 2.2 words,
  99.8% recall). Extraction takes 0.87 ms per page instead of 1.03 ms.
- `ww-scraper doctor [--json] [--storage DIR]` checks, in 0.2 s and without opening a network
  connection, what a run would otherwise find out halfway: Python and package versions,
  whether the storage directory can be written (one probe file, removed) and how much disk
  is free, which Chrome `"render": true` would use and whether it answers `--version` (a
  `WW_SCRAPER_CHROME` that points nowhere is a failure, not a silent fallback), the osmium
  package and `WW_SCRAPER_OSM_DIR` for `osmFile`, the User-Agent sent, proxy variables
  (ignored by design, reported so a crawl that cannot connect is explained), the API token
  and the webhook allowlist and secret. Secrets and proxy URLs are reported as set or not,
  never printed; extra browser arguments (`WW_SCRAPER_CHROME_ARGS`) by flag name only, since
  a value such as `--proxy-server=http://user:pass@...` can hold credentials; any
  `user:password@` in a reported value is hidden; text from the environment is made printable. Exit code 1 when a check
  fails. Before, `ww-scraper doctor` was taken as a media search for the word "doctor".
- A mistyped name gets the one that was probably meant: an unknown input field
  (`maxPage: unknown field (did you mean maxPages?)`, also in Polish, on the CLI, the HTTP
  API and MCP), an unknown actor in `run`, `task save`, MCP and `pipeline` steps
  (`website-crawler` -> `website-content-crawler`, `seo` -> `seo-audit`). Spelling is
  compared without case, `-` and `_`; with no close name the message is as before.
- A lone word one edit away from a command (`ww-scraper actor`, `ww-scraper exprot`) stops
  with ``did you mean `ww-scraper actors`?`` and exit code 2. Before, it ran the v0.1 media search
  for that word, with requests to every media source. A media search for such a word still
  works with any option added: `ww-scraper actor --limit 12`.
- A resumed crawl (`--resume RUN_ID`, after a kill, a crash or an abort) no longer saves pages it
  already has. The request queue survived a stop, but the duplicate guard's knowledge did not:
  pending print views and reordered-parameter variants of pages already saved looked new.
  Each page the guard registers now goes into the queue journal line that marks its request
  handled, and a resumed crawl replays them first; journals written by 0.10.0 still load.
  [`measurements/resume`](measurements/resume/README.md): a 300-page crawl killed with SIGKILL
  after 150 requests and resumed saved 38 pages a second time (13% of its 283 items); now 0.

## 0.10.0 (2026-11-28)

- `SECURITY.md`: how to report a vulnerability privately and what is in scope (SSRF,
  robots.txt, path traversal, the local API token, secrets in input, MCP output marking).
- CI runs with read-only `contents` permission and actions pinned to commit SHAs
  (`actions/checkout` v4.4.0, `actions/setup-python` v5.6.0).
- README Quickstart shows the output of a run from a fresh clone: 5 items (4 pages and the
  404 page), 1 robots.txt block, 1 duplicate.

- `places` 1.2.0 and `lead-list` 1.1.0 read a local OpenStreetMap extract (`osmFile`) instead
  of an Overpass server. The public instance was down for days; with a regional `.osm.pbf`
  (for example a voivodeship from download.geofabrik.de, fetched by hand or by your own
  script) the run needs no server, sends no request and gives the same records:
  - `osmFile` is a file name inside the directory set by `WW_SCRAPER_OSM_DIR`, never a path:
    a run started over the HTTP API or MCP cannot read other files. Without the setting the
    option is off. Symlinks out of the directory are refused.
  - Area: `lat` + `lon` + `radiusMeters`, or `bbox`. A city name needs its administrative
    boundary and is refused with a file. Ways get the centre of their bounding box, as
    Overpass reports it; relations are not read.
  - `OUTPUT` names the file, its replication timestamp and how many places matched before
    `maxResults`.
  - Needs the optional `osmium` package: `pip install "ww-scraper[osm]"`.

  Checked against the Overpass runs of 2026-11-13 (data of the same day): dentists with a
  website within 8 km of Gdańsk 56 of 56 identical (ids, coordinates, websites), 3 s;
  restaurants with a website within 8 km of Warsaw 585 of 586, 7 s from a 288 MB extract
  (the one missing lies 8004 m from the centre, on the edge of the circle).

- `media-collector` no longer fails silently. A run of every actor found it returning 0
  items with no warning: each source error was swallowed. Now:
  - `search(..., report={})` records per source what was found, what passed the live check,
    and the error or the reason it was skipped; the actor logs a warning for each, writes
    them to `OUTPUT.sources`, and ends FAILED when every source that ran failed.
  - Met: `/v1/search` was retired on 2026-10-01 (HTTP 410); the source uses `/v1.1/search`
    with `limit` and `offset`.
  - Wikimedia: thumbnails are served from `thumb.wikimedia.org`, which was not on the
    source's host allowlist, so every result failed the live check.
  - Openverse: one more try after a 502, 503 or 504 from its gateway on slow searches.
  - Pexels without `PEXELS_API_KEY` is reported as skipped, not as an empty answer.

  Live, query "mountain": 0 items before, 9 after (Openverse, Wikimedia, Met).

- `product-catalog` 1.3.0, from a check on 25 live shops (`bench/extract/live-check.md`:
  product data from 6, no extracted price wrong):
  - `priceSpecification` as a list (WooCommerce) gives the currency too, and a crossed-out
    `StrikethroughPrice` (or list price, MSRP) is never taken as the selling price.
  - a listing page keeps every product: products without SKU, GTIN or a URL of their own are
    told apart by name instead of sharing the page URL as one dedupe key.
  - a category written as HTML links is text.
- microdata: a text property on a link (`<a href="/p/1" itemprop="name">Laptop</a>`) reads the
  link text; URL properties (`url`, `image`, `availability`, ...) still read the href. A name
  cut by the card (`Asus VivoBook...`) is completed from the link's `title`.
- `bench/extract`: 14 encodings (new: `price-spec-list`, `microdata-listing`), 350 pages.

- `product-catalog` 1.2.0, measured by a new extraction bench (`bench/extract`: 12 encodings,
  known answers, 71% of fields right before, 100% after):
  - prices in local formats: `1.299,00`, `1 299,00`, `1'299.50`, `12.345.678,90`, and with a
    currency sign or code (`49,99 zł`, `$49.99`, `EUR 1 299,00`). They used to come out a
    thousand times too small or as no price at all. A lone dot stays a decimal mark, as
    schema.org writes prices.
  - `@graph` nodes joined by `@id`: an Offer or Brand kept as its own node is read into the
    product (one level, so a reference cycle cannot recurse).
  - microdata (`itemscope`/`itemprop`) when a page has no JSON-LD product.
  - availability as one schema.org name whatever the spelling (`in stock`, `in_stock`,
    `http://schema.org/InStock`); unknown names are kept as written.
  - entities in JSON-LD text decoded (`Kawa &amp; herbata`), image and product URLs made
    absolute, non-http(s) image URLs dropped; Open Graph `product:retailer_item_id` and
    `product:brand` read as SKU and brand.
- JSON-LD with a raw newline or tab inside a string parses (it used to count as invalid and
  lose the whole block).
- Pages expose `microdata`: top-level items in the shape of JSON-LD, bounded to 50 items,
  2,000 properties and 2,000 characters per value. `structured-data` returns them and counts
  `withMicrodata`; `seo-audit` lists `microdataTypes` and no longer reports "no structured
  data" for a page that has microdata.
- `bench/crawl` measured again on 0.9.0: 508 downloads and 0 duplicate items against Crawlee's
  2,500 and 2,000, 1.5 s against 5.9 s.

- Rendering: a page whose raw HTML looks script-built and that gains no text from
  `"render": true` (a cold browser can spend its time budget before the page's scripts
  run) is rendered once more with three times the wait. If it is still empty it is counted
  in `stats.renderEmpty` with a warning; a retry that helped counts in `stats.renderRetried`.
- `docs/comparison.md`: a second measured site, rendered with JavaScript, and why the hosted
  crawler saved more pages than its limit.

Fixes from a review of the measurement fixes:

- Run log lines and stored failure reasons keep only printable text: an escape sequence
  or bidi override in a `Server` header or a redirect target can no longer reach the
  terminal of whoever tails the log. The robots.txt `server` field keeps printable ASCII.
- `places`: the status probe URL is built from URL parts, so an endpoint without a path or
  with a query string probes the right page; the busy pause can be aborted; `HTTPS://`
  endpoints are accepted.
- `sitemap`: the queue of index entries never grows past what `maxSitemaps` can fetch (a
  hostile index with a million entries no longer fills memory), a run lists at most
  2,000,000 URLs across all origins, and `truncated` is true only when something was
  actually left out.
- `places` checks each Overpass instance's `/api/status` (10 s) before the query. A server
  whose web front answers while the backend hangs used to cost two 75 s timeouts and five
  minutes in all; it now fails in about 10 s with a message saying what to do.
  `WW_SCRAPER_OVERPASS` (comma-separated https URLs) sets instances of your own or of an
  operator you trust. No other public instance is added: the main one disallows the API in
  robots.txt, one is for listed users only, one covers a single country, and the choice of
  a third-party operator is left to whoever runs the scraper.
- `places` output says `phonesMasked`: business phones come from open data, but a sole
  trader's number is personal data, so they stay masked unless `redactPii` is off.
Defects found while measuring 150 local business sites; seven of them changed results.

- `contact-details` read nothing from the third or fourth start URL on: each site's crawl
  used the run's durable queue, which already counted the pages of the sites before it.
  Every site now gets its own page budget.
- `contact-details` takes address and phone from every schema.org business subtype
  (Dentist, BeautySalon, HairSalon, CafeOrCoffeeShop, FoodEstablishment and the rest of
  the LocalBusiness tree), not only from a short list.
- `sitemap`: `maxSitemaps` and `maxUrls` apply per origin, and each origin reports
  `truncated`. One site with 300,000 URLs used to leave every site after it at `urls: 0`.
- `places`: `onlyWithWebsite` is part of the Overpass query, so `maxResults` counts places
  with a website (before, it cut the list first, inside one map tile). The second default
  server was the same machine as the first and is gone; a failure suggests `endpoint`. A
  busy answer (429/504) is tried once more after 30 s.
- `llms-txt`: a UTF-8 BOM (written by Yoast and All in One SEO) no longer fails the H1 check,
  an empty file is not `present`, and a file that could not be checked is `present: null`.
- `seo-audit`: a page with no document (dead host, error without HTML) scores 0, not 90; a
  start URL that could not be read is a dataset item with `measured: false`; `sitemapXml`
  and `llmsTxt` are `null` when they could not be checked.
- robots.txt messages: a 401/403 names the server and says it is usually a bot filter; a
  block after a redirect names the other site's robots.txt; TLS errors give the cause
  (certificate for another host, expired, self-signed, incomplete chain).
- The CLI no longer prints a dataset path for a run that wrote no items.
- Hostile markup can no longer stall or crash extraction: tables nested in table cells
  used to be rendered again at every level above them (20 levels took 7 s, each further
  level doubled it), and pages nested thousands of elements deep hit Python's recursion
  limit. Tables now walk only their own rows, the tree stops nesting at 160 levels, and
  the share-bar check walks at most 200 elements per candidate.
- Python client: a base URL with `\`, `@`, whitespace or control characters is refused, and
  the host must be the same literal loopback IP for `urlsplit` and for urllib3, which is
  what requests connects to. Before, `http://evil.com\@127.0.0.1:8765` passed the loopback
  check and the Bearer token went to evil.com. The JavaScript client refuses the same
  characters and checks that every request stays on the base URL's origin.
- API: `Content-Length` must be plain digits. `-1` used to read the body to the end of the
  connection, past the 1 MB cap; `+5`, `1_0` and the like are refused too. A refused body
  now also stops the handler: a PUT over 1 MB used to answer 413 and then store an empty
  record.
- NaN and infinity are refused everywhere a number comes in: JSON bodies, `checks` and
  webhooks on the API, MCP messages and CLI `--input` are parsed without `NaN`/`Infinity`
  (and `1e999`), `"type": "number"` fields reject non-finite values, and `?timeout=nan` is a
  400. Before, `timeoutSecs: NaN` passed `minimum: 0`, its timer never fired and a
  synchronous call lost its 300 s cap.
- MCP: every `call_actor` run has caps on time, stored items, HTTP requests and bytes
  (defaults 300 s, 1000, 2000, 200 MB; ceilings 3600 s, 10000, 20000, 1 GB), set with new
  arguments `maxStoredItems`, `maxRequests`, `maxBytes` or as run options in `input`. New
  `ww-scraper mcp --allow-host HOST` (repeatable) limits MCP runs to those hosts: start URLs
  on other hosts are refused, and the crawler checks every request and redirect.
- Runs started with `ctx.call_actor()` (pipeline and lead-list steps) are held to the
  caller's budgets: at most what is left of its `maxRequests` and `maxBytes`, at most its
  `maxItems`, and what they use counts against the caller (`stats.calledRequests`,
  `stats.calledBytes`). Before, a step under a capped run had no cap of its own.
- MCP: `statusMessage` and check names in `call_actor`, `get_run` and `list_runs` come back
  as `{"untrusted": "..."}`, capped at 2000 characters, since they can quote a web page.
- With `--allow-host`, rendered pages are held to the allowlist as well: the browser's
  filtering proxy refuses every other host, subresources included. Before, only the
  crawler's own requests were checked and the browser could load any public host.
- Stored and logged URLs lose their userinfo (`user:password@`), and the values of
  credential-like query parameters (`key`, `token`, `access_token`, `signature`, `password`,
  `code` and similar) become `[secret]`. Secret input values are masked in every
  URL-encoded form (any safe set, upper or lower hex) and JSON-escaped, not only as is.
- Secret input values are masked as `[secret]` (also URL-encoded) in the run record's
  `statusMessage`, in `FAILED_REQUESTS` and in `ctx.set_status_message()`, not only in the
  log, so the API, MCP and webhook payloads no longer carry them. Actors can use
  `ctx.mask(text)`.
- Webhooks: an entry that is not a URL string or `{requestUrl, eventTypes?}` is skipped with
  a log line instead of raising before the run started, which left it RUNNING; the API
  answers 400 for such a list.
- Record keys are at most 200 characters (with the `.json` sidecar and the temporary name,
  a 256-character key went over the file-name limit). `delete_run` takes only run ids, so a
  named storage cannot be removed through it. Secret values of a run that is aborted while
  waiting for a slot are dropped, and at most 1024 prepared runs hold secrets in memory.
- The browser's filtering proxy sends one request per plain-HTTP connection
  (`Connection: close`, nothing after the request body is relayed). Before, a kept-alive
  browser connection sent later requests for other hosts to the first host. Chunked request
  bodies through it are refused.

- Markdown leaves out share bars (elements labelled as share tools, or made of links that
  only post the page to a social network) and Cloudflare's obfuscated e-mail links
  (`/cdn-cgi/l/email-protection`), which carry an encoded address. A class name alone
  ("market-share") does not drop content.
- `title` and `description` are decoded once more when the site double-escapes them
  (`Q&amp;amp;A` in the source used to read `Q&amp;A`).
- robots.txt that cannot be read because of the network (timeout, refused connection, DNS)
  is retried twice with backoff. If it still fails, the page is a recorded failure
  (`network: robots.txt not read: ConnectTimeout ...`, `stats.robotsUnread`), not a
  robots.txt block, and the origin is asked again after 60 s. Before, one passing network
  error was reported as "robots.txt unreachable (HTTP 0)", counted in `robotsBlocked` and
  cut the whole origin off for the rest of the run (18 of 60 sites in one research run).
- A 4xx/5xx answer with an unexpected content-type is reported by its status first
  (`HTTP 402 (content-type: none)`), not by the content-type alone.
- String-array inputs such as `startUrls` also take `{"url": "..."}` objects, the shape
  other scraping platforms use, so their inputs can be reused as they are.
- Input validation enforces `pattern`; `acceptLanguage` rejects anything but language
  tags, so it cannot carry a second header.
- A start URL that answers 4xx or 5xx is now a recorded failure (`stats.failed`,
  `FAILED_REQUESTS`, a warning in the run log) in `website-content-crawler`,
  `contact-details`, `product-catalog` and the careers-page path of `job-postings`. Before,
  a wrong address ended as an empty run with status SUCCEEDED and nothing in the log.
- `website-content-crawler` counts pages that return no text in `stats.emptyPages` and logs
  a warning with a `render:true` hint; such pages are usually built by scripts.
- New input `acceptLanguage` on `website-content-crawler`: sent as `Accept-Language` with
  every request and passed to headless Chrome, so a site that picks its language from the
  visitor's location returns the same version on every run.
- Main content of listing pages: when a page holds several top-level `<article>` elements and
  none dominates, the Markdown keeps the list they share instead of the first item only (a
  200-page crawl of a book catalog: 1.0 price per listing page before, 10.89 after). One long
  article next to short teasers still wins on its own.
- docs/comparison.md: the same 200-page crawl measured on a hosted scraping platform at two
  memory sizes and on ww-scraper (time, pages, memory, cost, content on shared URLs).
- `"autoscaleConcurrency": true` on every actor with `maxConcurrency`: workers start at two
  and move between one and `maxConcurrency` with the machine's 1-minute load per CPU
  (down above 0.9, up below 0.6) and, on Linux, available memory (down under 10%). Off
  by default; per-host spacing and Crawl-delay are unchanged. The current value is the
  `concurrency` counter.
- Browser interaction: `waitForSelector` and `browserActions` (`click`, `scroll`, `wait`,
  `waitForSelector`; at most 20, nothing else) on every actor that renders. With any of
  them, or with screenshots or PDFs, Chrome is driven over `--remote-debugging-pipe`
  (stdlib client in `ww_scraper/cdp.py`, no debugging port) behind the same filtering
  proxy and flags. Invalid actions are refused before the run starts.
- Screenshots and PDFs: the new `screenshot` actor, and `screenshot` (`viewport` or
  `fullPage`), `screenshotFormat` and `pdf` on `website-content-crawler`. Files go to the
  run's key-value store as `screenshot-<hash>.png|jpg` and `page-<hash>.pdf`; items carry
  their keys and API paths. The console shows thumbnails (CSP `img-src` now allows `blob:`
  for them) and `ww-scraper report` embeds up to 60.
- `"render": "auto"`: pages are rendered only when their HTML looks built by scripts (an
  empty app root, a noscript notice, almost no text beside scripts), and a host stops
  being rendered after three renders that added no text. New counter `renderSkipped`.
- `ww-scraper mcp`: an opt-in Model Context Protocol server over stdio (JSON-RPC 2.0, one
  message per line) with `list_actors`, `describe_actor`, `call_actor`, `get_run`,
  `list_runs` and `get_dataset_items`; `--read-only` drops `call_actor`. Runs use the same
  gates as the CLI, loopback stays refused, results are capped (1000 items, 200,000
  characters, 3600 s) and marked as untrusted content. No network port is opened.
- New actors, each built on published structured data or an official API:
  `articles` (schema.org Article, NewsArticle, BlogPosting and subtypes, with Open Graph
  article tags as a fallback; `publishedAfter`, optional Markdown body, rich-result gaps in
  `issues`), `events` (schema.org Event and its subtypes: dates, status, place, address,
  organizer, performers, cheapest offer; past events skipped by default) and `package-info`
  (npm, RubyGems and Packagist JSON APIs; maintainer names and e-mails are never read).
  PyPI is not supported because pypi.org's robots.txt disallows its JSON API.
- `article:*` Open Graph tags are now kept in a page's `og` data next to `og:*` and
  `product:*`.
- Console screens: Tasks (saved tasks, run with one click), Storage (named datasets and
  key-value stores, optionally every run storage, with newest items, keys and downloads)
  and History (runs per day by final status over 30 days from `/v2/stats/runs`, with a
  legend, a table view, success rate, median duration and the latest 50 runs). The chart
  is built with DOM calls under the same strict Content-Security-Policy.
- Run times in any ISO 8601 form are now read by `purge` and `/v2/stats/runs`; before, a
  record with a time not written by ww-scraper itself was skipped.
- RAG output: `--format chunks` on `export` (`?format=chunks&chunkSize=&chunkOverlap=` on the
  API) writes one JSON line per Markdown chunk with a stable `id`, `url`, `title`,
  `headingPath`, `chunkIndex`, `chunkCount` and `text`. Chunks follow headings, then
  paragraphs, with a character overlap; fenced code is never split at a `#` line.
  `ww_scraper.loaders.DatasetLoader` loads a dataset (by id or name) as documents with
  `page_content` and `metadata`, as a LangChain `BaseLoader` when `langchain_core` is
  installed and without any dependency otherwise; `to_llama_index()` converts for
  LlamaIndex.
- Post-run checks: `"checks"` in the run options (`--checks JSON` on `run`, `task save` and
  `task run`, `?checks=` on the API, or a top-level input key) with `minItems`, `maxItems`,
  `maxFailed`, `maxFailedRatio`, `maxDurationSecs`, `statuses` and `fieldFillRate`
  (`{"email": 0.5}`, dotted paths allowed). They are evaluated after the run and stored on
  the record as `checks` (`passed` plus one result per check); the status is not changed.
  The CLI exits with code 3 when a check failed, and webhooks without `eventTypes` also get
  `ACTOR.RUN.CHECKS_FAILED`.
- Run timeout: `--timeout SECS` on `ww-scraper run`, `?timeout=` on the API, or
  `"timeoutSecs"` as a top-level input key. A run over its time is asked to stop, shows
  TIMING-OUT while the actor winds down and ends TIMED-OUT with the items it stored. A stop
  asked through the API shows ABORTING until the actor stops. New webhook event
  `ACTOR.RUN.TIMED_OUT`.
- Live status messages: `ctx.set_status_message(text)` writes the text to the run record at
  once (redacted like any output); `ww-scraper runs`, `GET /v2/actor-runs/<id>` and the
  console run page show it.
- Named storages: `ctx.dataset("name")`, `ctx.kv("name")` and `ctx.queue("name")` open a
  storage shared by every run that uses the name; the run's own storages stay per run.
  Items pushed to a named dataset are redacted like `ctx.push_data`. The run option
  `datasetName` (CLI `--dataset NAME`, API `?dataset=`) appends a run's items to a named
  dataset, so weekly runs can build one list. A name cannot look like a run id.
- `ww-scraper purge --older-than 30d [--dry-run]` deletes finished runs older than the age,
  with their record, log, report and unnamed storages. Named storages and runs still going
  are never touched; `--dry-run` lists what would go and its size.
- Tasks: `ww-scraper task save <name> <actor> --input JSON [--timeout] [--dataset]`, `task
  list`, `task show`, `task run <name> [--input JSON]` (merged over the saved input key by
  key), `task delete`. Stored as `storage/tasks/<name>.json`, validated when saved and when
  run; the run record carries `taskName`.
- Schedules: `ww-scraper schedule --task NAME` prints a cron line and plist that run the
  task; `@hourly`, `@daily`, `@weekly`, `@monthly` and `@yearly` are accepted; the output
  says which time zone applies and `--tz` adds a `CRON_TZ` line. Still prints only.
- Export views on `ww-scraper export` and `GET /v2/datasets/<id>/items`: `omit` (keys or
  dotted paths), `flatten` (nested objects become `a.b` keys, for CSV and XLSX), `unwind
  FIELD` (one row per list element, object elements merged into the row), `desc` (newest
  first), `clean` (no `#hidden` keys, no empty items); `fields` now takes dotted paths.
- `--format rss` (API `format=rss`): an RSS 2.0 feed from items with a title, name or url
  field, with `pubDate` from the first date-like field; only http(s) values become links.
- Actor chaining: `ctx.call_actor(name, input)` runs another actor in the same process and
  returns its final record. The called run has its own run id and unnamed storages,
  `parentRunId` pointing back (the caller lists `childRunIds`), at most the caller's
  remaining time, and stops when the caller is aborted; nesting stops at four levels.
- `lead-list` actor: `places`, then `contact-details` on every place with a website, merged
  into one record per business (name, category, address, website, e-mails, phones, social
  profiles, source with the OSM link, ODbL attribution and pages read). The PII defaults of
  both actors are kept.
- `pipeline` actor: steps run one after another, a field of one step's items feeding the
  start URLs of the next (`sitemap` then `seo-audit`); every step's input is validated before
  the first one starts.
- Run budgets: `maxItems`, `maxRequests` and `maxBytes` (CLI `--max-items` and so on, API
  query parameters, top-level input keys or task options) stop a run cleanly: it ends
  SUCCEEDED with `stopped at maxItems=100`, and `maxItems` keeps exactly that many items.
- Actor state: `ctx.use_state(default)` returns a dict saved to the run's key-value store
  (`STATE`) every 60 seconds and whenever the run ends, in any status; a resumed run gets
  it back.
- Request queue: `add(url, forefront=True)` puts a request at the head of the queue, and
  `add_many(requests, forefront=False)` adds a batch in one journal write; the journal
  replays both in the same order after a crash.
- `POST /v2/actor-runs/<id>/resurrect[?timeout=]` runs a finished run (SUCCEEDED, FAILED,
  ABORTED or TIMED-OUT) again with its stored input and its storages; 409 for a run that is
  still going. The console run page has a "Run again" button for it.
- Webhook events `ACTOR.RUN.CREATED` and `ACTOR.RUN.RESURRECTED`, sent when a run starts or
  is resumed, to webhooks that list them in `eventTypes`; without `eventTypes` a webhook
  still gets only the four finish events.
- Input schemas: `pattern` (also on string list items), `errorMessage` (one text, or per
  keyword), YYYY-MM-DD dates for `editor: "datepicker"`, and form hints `prefill` (shown,
  not applied like `default`), `sectionCaption` / `sectionDescription` (grouped in the
  console form), `editor` (`textarea`, `json`, `datepicker`, `hidden`).
- Secret inputs: a field with `"secret": true` reaches the run but is never written to the
  stored `INPUT`, a task file or the run log (its value is replaced by `[secret]`); with
  `"env": "NAME"` it is read from that environment variable when not given, which is also
  how a task or a resumed run gets it. The console shows it as a password field.
- Actor schemas (`ww_scraper/schema.py`):
  - `output_schema`: named outputs with URL templates, resolved into the run record as
    `output` and listed on the console run page;
  - `dataset_schema`: a JSON Schema for one item, checked on every push (one invalid item
    rejects the whole push with `SchemaValidationError`, counted as `invalidItems`), plus
    named views used by `export --view NAME` and `?view=NAME`;
  - `kv_schema`: collections of keys (`key` or `keyPrefix`) with allowed content types and
    a JSON Schema, checked on `ctx.set_value`; `KeyValueStore.keys(collection=...)`.
  - `job-postings`, `places`, `contact-details`, `product-catalog` and `lead-list` declare
    item schemas and an overview view.
- API: `GET /v2/acts/<name>`; `POST /v2/acts/<name>/run-sync-get-dataset-items` (one call
  in, items out, in any export format and view) and `.../run-sync` (returns `OUTPUT`), both
  capped at 300 s; list, read and delete datasets, key-value stores and request queues
  (`?named=1` for named ones; a running run's storages are refused with 409); store keys
  with `?collection=`; `PUT` and `DELETE` of one record; queue `requests` and `head`;
  `DELETE /v2/actor-runs/<id>`; task routes (`/v2/actor-tasks`); run statistics
  (`/v2/stats/runs`); and the whole API as OpenAPI 3.1 at `/v2/openapi.json` and in
  `docs/openapi.json`.
- `ww_scraper.client`: `Client` and `AsyncClient` for a running `ww-scraper serve`: runs
  (start, wait, call, run-sync items, abort, resurrect, log), storages, records, tasks and
  stats; connection errors, 429 and 5xx retried with exponential backoff and Retry-After;
  refuses a non-loopback base URL.
- `clients/js/ww-scraper-client.mjs`: the same client for Node 18+ in one dependency-free
  file; other languages can generate one from `docs/openapi.json`. Like the Python client
  it accepts only a literal loopback base URL (`127.x.x.x` with every octet <= 255, or
  `[::1]`); `localhost` and names such as `127.0.0.1.nip.io` are refused.
- `ww-scraper serve --max-runs N`: at most N runs execute at once; the others stay READY
  with a status message until a slot is free, and can be aborted while they wait.
- Actor versions: `Actor.version` (the package version when not set) is shown by
  `GET /v2/acts` and written to each run record as `actVersion`.

## 0.9.0 (2026-11-12)

- Four ready actors for the categories people most often buy ready-made scrapers for, each
  built on official endpoints or published structured data:
  - `job-postings`: Greenhouse and Lever public job-board APIs, the posting list an Ashby
    board page publishes in its own HTML (the Ashby API host answers robots.txt with 401,
    which this crawler reads as a refusal) and schema.org `JobPosting` on any careers page; one normalised record (title, company, location,
    remote, salary, department, employment type, posted date, apply link); keyword,
    location and remote filters; `watchName` reports only postings new since the last run.
  - `places`: OpenStreetMap through public Overpass instances whose robots.txt allows API
    use, the next one tried when one does not answer; 32 ready categories or raw tags, in a city, a radius or a box; ODbL attribution in
    every record; tag values are validated before they reach the query.
  - `product-catalog`: schema.org Product, ProductGroup variants, AggregateOffer and Open
    Graph product tags; prices parsed in both `49,99` and `1,299.00` styles; duplicates
    removed by GTIN or SKU; merchant-feed problems flagged per record.
  - `contact-details`: e-mails, phones, social profiles, address and VAT id from the home,
    contact, about and imprint pages; role addresses kept, personal addresses and phones
    found only in running text masked unless `redactPii` is off.
- Page parsing keeps `mailto:` and `tel:` links (`Page.contact_links`), the text of
  `<footer>` and `<address>` (`Page.contact_text`) and `product:*` Open Graph properties.
- JSON endpoints are read through the same crawler (robots.txt, pacing, SSRF guard); DNS
  failures are tried again, while timeouts and resets are left to the crawler's own retries
  so attempts do not multiply. One failing board no longer ends a run.
- The crawler now bounds the whole response body, not only each read: a server that
  keeps trickling a few kilobytes at a time can no longer hold a fetch for minutes
  (`body_timeout`, default three times the read timeout and at least 60 s). A missed body
  deadline is reported, not retried.
- 19 new tests against a local server imitating the APIs, an Ashby board page and three
  kinds of websites, plus a server that drips its body (191 in total). Checked live on
  2026-11-12 against Greenhouse, Lever and Ashby boards (2,000 postings).

## 0.8.0 (2026-11-12)

- Web console at `/console` on the local API (`ww-scraper serve` prints the link).
  - Runs list with live status; a run page with counters, log, items table, abort and
    downloads in every export format; a start form generated from each actor's input
    schema (strings, numbers with limits, enums, booleans, string lists, JSON).
  - Three static files, no dependencies and no build step, shipped as package data.
  - Served with `script-src 'self'`, no inline script or style, `frame-ancestors 'none'`.
    The page holds no data and needs no token; the `/v2` routes it calls still do. The
    Host guard applies to the console too.
  - The token is passed in the URL fragment and kept in `sessionStorage`; scraped values
    are only ever written as text, and only `http(s)` values become links.
- `GET /v2/actor-runs/<id>/log` returns the last 256 KB of a run log (`CSP: sandbox`).
- A running run reports the items stored so far in `itemCount`.
- `GET /` redirects to `/console`.
- 9 new tests, one of them in headless Chrome with a hostile item (172 in total).

## 0.7.0 (2026-11-12)

- Duplicate pages are skipped (`ww_scraper/dedupe.py`, on by default in `crawl()`).
  - Queue keys sort query parameters and drop tracking parameters: `utm_*`, `mtm_*`,
    `gclid`, `fbclid`, `msclkid` and 20 other click ids. Values keep their encoding;
    repeated names keep their order.
  - Every fetched page registers its request URL, final URL and `rel=canonical`. A URL that
    leads to a registered page is not fetched, and a redirect to one stops after the
    first hop.
  - From canonicals the crawler learns, per host, which parameters and whether the
    trailing slash do not change the page: after 3 agreeing pages, never after one
    disagreeing page. A canonical is trusted only when it keeps the host and the path (up
    to the slash), so a site that points every page at its home page loses nothing.
  - Duplicates are counted in `stats["duplicates"]` and do not reach `on_page`.
    `crawl(..., dedupe=False)` or `crawler.dedupe = False` restores 0.6 behaviour.
  - A durable queue written by 0.6 resumes, but URLs whose key changed (parameter order,
    tracking parameters) can be fetched once more.
- `bench/crawl`: ww-scraper and Crawlee 3.18.2 on a generated 500-page site with the usual
  duplicate URLs, same budget (10 in flight). ww-scraper: 510 page downloads, 0 duplicate
  items, 1.6 s, 35 MB. Crawlee: 2,500 downloads, 2,000 duplicate items, 8.3 s, 389 MB.
  Method and limits in `bench/crawl/README.md`.
- Tests: 149 to 163.

## 0.6.0 (2026-11-12)

- Dataset export in six formats: `json`, `jsonl`, `csv`, `xlsx`, `xml` and `html`, from the
  CLI (`--format`, `--fields`, `--out`) and the local API (`format=`, `fields=`).
  - `xlsx` is written with the standard library. Text goes in inline-string cells, which
    a spreadsheet never evaluates, so `=HYPERLINK(...)` from a scraped page stays text.
    Checked by reading the file back with LibreOffice. Same items give the same bytes.
  - `xml` puts keys in a `name` attribute (scraped keys are rarely valid element names)
    and drops the characters XML 1.0 cannot hold.
  - `html` is one self-contained table, every value escaped, with a CSP that forbids
    scripts; the API also serves it with `Content-Security-Policy: sandbox`.
  - `fields` keeps only the named keys, in that order, in every format.
- Tests: 145 to 149.
- `bench/safety`: ww-scraper and Crawlee 3.18.2 against one hostile local site, measured
  from the server's request log (robots.txt, redirect to the metadata address, Retry-After,
  CSV formulas). Results and method in `bench/safety/README.md`.

## 0.5.0 (2026-11-12)

- Adaptive pacing per host. A 429 or 503 slows the whole host down, not only the request
  that got it: its interval doubles (first step 0.5 s, cap 60 s) and the run counts it as
  `throttled`. Every ten plain successes in a row ease the interval back by a quarter, and
  it never goes below the configured interval or the robots.txt Crawl-delay. The HTML run
  report shows the count. `crawler.adaptive = False` keeps the old fixed pacing.
- Tests: 140 to 145.

## 0.4.0 (2026-11-11)

- JavaScript rendering (`"render": true`): pages are re-read through a local headless
  Chrome. The page URL passes the crawler's gates first, and every connection the browser
  opens goes through a filtering proxy (`ww_scraper/proxy.py`) that refuses private,
  loopback and link-local addresses. If no browser is installed the raw HTML is used and
  the run records `renderFailed`.
- Concurrent crawling (`"maxConcurrency"`, up to 16): several pages in flight, never two
  requests to one host closer than `minIntervalSecs`. One robots.txt request per origin.
- Your own actors: `ww-scraper init <name>` writes a working one-file actor,
  `ww-scraper run ./file.py` runs it with the same gates as the built-in ones. The local
  API never loads a path.
- `ww-scraper runs` lists runs; `ww-scraper report <run-id>` writes a self-contained
  HTML report (no scripts, no external references, all values escaped).
- `change-monitor` revalidates instead of re-downloading: a page seen before is asked
  for with `If-None-Match` / `If-Modified-Since`, a 304 counts as unchanged (`notModified`
  in OUTPUT) and the links it had last time are still followed. Validators echoed back to a
  server are checked first (one printable line, at most 200 characters, a real HTTP date).
  `"conditionalRequests": false` turns it off.
- Tests: 122 to 140.

## 0.3.0 (2026-11-11)

- Renamed from `lustro` to `ww-scraper`: package `ww_scraper`, command `ww-scraper`,
  environment variables `WW_SCRAPER_*`, webhook headers `X-WW-Scraper-*`, User-Agent and
  robots token `ww-scraper`. There are no compatibility aliases for the old names.
- robots.txt is now parsed by `ww_scraper/robots.py` following RFC 9309: `*` and `$`
  wildcards, longest match, `Allow` wins a tie, most specific group. Matching is linear.
- New actors: `robots-audit`, `structured-data`, `change-monitor`, `feed-reader`
  (eleven in total).
- Pages now expose JSON-LD objects, Twitter card tags and advertised feeds.
- Tests: 102 to 122.

## 0.2.0

Local, compliant scraping platform primitives (datasets, key-value stores, request queues, runs), plus seven actors.

- Storage under `./storage/` (`WW_SCRAPER_STORAGE_DIR`): `Dataset` (JSONL, export
  json/jsonl/csv with formula-injection guard), `KeyValueStore` (files + content-type),
  durable `RequestQueue` (dedup by `unique_key`, resumable), run records
  `storage/runs/<id>.json` with READY/RUNNING/SUCCEEDED/FAILED/ABORTED, times, counters.
- `Actor` with a dict `input_schema` and a small validator (errors in English or Polish),
  `RunContext` (dataset, kv, queue, log, polite session, stats), `run_actor()`, resume
  via `--resume <run-id>`.
- `PoliteCrawler`: robots.txt per origin (cached, Crawl-delay), per-host interval with a
  0.5 s floor, retry/backoff on 429/5xx honouring Retry-After, max pages/depth,
  same-origin + include/exclude globs, SSRF check on every redirect hop, content-type
  filter, byte limit.
- Stdlib HTML extraction: main content to Markdown, metadata (title, description,
  canonical, og:*, lang, h1-h3, JSON-LD types, robots meta, hreflang), links, images.
- Actors: `website-content-crawler`, `sitemap`, `seo-audit`, `security-headers`,
  `llms-txt`, `link-checker`, `media-collector`.
- PII (e-mail, phone) redacted by default in stored output.
- Local API on 127.0.0.1 (`ww-scraper serve`, optional Bearer token, Host-header guard):
  `/v2/acts`, `/v2/acts/<name>/runs`, `/v2/actor-runs/<id>`, dataset items,
  key-value records. Signed (HMAC-SHA256) webhooks to allowlisted hosts only.
- CLI: `run`, `actors`, `export`, `serve`, `schedule` (prints cron + launchd, installs
  nothing), `testsite`; `ww-scraper "<query>"` media search unchanged.
- Offline test suite against a bundled local test site (robots Disallow, sitemaps,
  redirects, SSRF redirect, 429 Retry-After, security headers). 127.0.0.1 is reachable
  only through the explicit `allow_loopback` test switch.
- No new core dependencies (standard library + requests).
- Security hardening: API token required by default (random token printed once,
  `--no-auth` to opt out), JSON-only POST (415), foreign `Origin` refused (403);
  DNS-rebinding-safe connections (resolve once, validate all addresses, connect to the
  validated IP, re-check the peer, on every hop); address policy = globally routable
  unicast only, also for IPv4 embedded in IPv6 (mapped, 6to4, Teredo, NAT64);
  linear-time sitemap tokenizer.

## 0.1.0

First release.

- Compliant collector core: `search(query, sources=..., limit=..., verify=...)` returning
  live-verified `Resource` items with provenance and license.
- Sources: Openverse, Wikimedia Commons, Pexels (`PEXELS_API_KEY`), Met Museum (CC0).
- Compliance spine: per-host rate limiting (`PoliteSession`), `robots_ok()` gate for
  page-based sources, SSRF host allowlist with per-redirect checks, decompression-bomb
  guard, honest self-identifying User-Agent. No proxies, no evasion. See `COMPLIANCE.md`.
- Live verification: HTTP 200 + `image/*` + real decoded dimensions, byte-capped.
- CLI: `python -m ww_scraper "<query>" [--sources ...] [--limit N] [--no-verify] [--json]`.
- Tested: offline unit + structural tests; CI on every push/PR.
