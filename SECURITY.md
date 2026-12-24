# Security policy

## Supported versions

Security fixes go into `main` and the next release. Only the latest release on
[GitHub Releases](https://github.com/WWIntegrations/ww-scraper/releases) is supported.

## Reporting a vulnerability

Please report privately through GitHub: **Security > Report a vulnerability** on this
repository (private vulnerability reporting). Do not open a public issue for a
vulnerability.

Include the version (`pip show ww-scraper` or the wheel name), the command or input that
triggers the problem, and what you expected instead. A minimal input JSON and the run log
help most. You will get an answer in the advisory thread; a confirmed issue gets a fix, a
regression test and a CHANGELOG entry that credits you unless you ask otherwise.

## What counts as a vulnerability here

ww-scraper fetches untrusted pages, so these are in scope:

- reaching a private, link-local or cloud metadata address, or a loopback address without
  `--allow-loopback` (SSRF), including through redirects, DNS rebinding or the rendering proxy;
- reaching a host that `--allow-host` does not name;
- fetching a path that robots.txt disallows for ww-scraper, however the path is written, or a page that leads the
  browser of `render` there;
- an answer or a page that holds a run past its time limit, or that takes time or memory out of proportion to its length;
- a cookie that is sent to another host than those it was set for;
- reading or writing files outside the storage directory or `WW_SCRAPER_OSM_DIR`
  (path traversal, symlinks), from the CLI, the local HTTP API or the MCP server, also when
  somebody else has made that storage directory;
- the local API (`ww-scraper serve`) accepting a request without its token when it was not
  started with `--no-auth`, or binding to anything other than a loopback address;
- a secret passed as actor input (for example an API key) landing on disk or in a log;
- page content that makes the MCP server or the console run a command, or that is returned
  to an agent without the untrusted-content marking;
- terminal escape sequences from a page reaching your terminal unescaped, or a cell of an
  exported CSV or XLSX file that a spreadsheet takes for a formula.

Out of scope: a site blocking ww-scraper, results that differ from what a browser shows,
and anything that needs evasion features ww-scraper deliberately does not have (see
"What ww-scraper deliberately does NOT do" in the README).
