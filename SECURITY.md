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
- fetching a path that robots.txt disallows for ww-scraper;
- reading or writing files outside the storage directory or `WW_SCRAPER_OSM_DIR`
  (path traversal, symlinks), from the CLI, the local HTTP API or the MCP server;
- the local API (`ww-scraper serve`) accepting a request without its token when it was not
  started with `--no-auth`, or binding to anything other than a loopback address;
- a secret passed as actor input (for example an API key) landing on disk or in a log;
- page content that makes the MCP server or the console run a command, or that is returned
  to an agent without the untrusted-content marking;
- terminal escape sequences from a page reaching your terminal unescaped.

Out of scope: a site blocking ww-scraper, results that differ from what a browser shows,
and anything that needs evasion features ww-scraper deliberately does not have (see
"Limitations" in the README).
