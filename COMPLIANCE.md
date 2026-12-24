# Compliance

ww-scraper is the *compliant* alternative to aggressive scraping stacks. This document maps
the legal and ethical risk criteria for data collection to exactly how ww-scraper handles each
one. The rule throughout: **when something is not clearly permitted, ww-scraper refuses it** -
it never disguises a request to get around a control.

## Criteria

### 1. Kind of data (personal data / GDPR-RODO)
- **Permitted:** public, non-personal data from official, unauthenticated APIs - media,
  licenses, public metadata.
- **Risky:** personal data (GDPR/RODO) without a legal basis, or confidential data behind
  a login.
- **ww-scraper:** queries only public, unauthenticated or official-key APIs (Openverse,
  Wikimedia Commons, Pexels, job boards, package registries, OpenStreetMap) and public pages. It never logs in,
  never touches login-gated content, and collects media, page content, business data and technical metadata - not
  personal profiles.
- E-mail addresses and phone numbers are **redacted by default** in every
  dataset item (and in Markdown / generated text) before anything is stored
  (`redactPii: true`). Turning it off is an explicit per-run input and the operator's
  legal-basis decision. Two actors are made for contact data, `contact-details` and
  `lead-list`: by default they keep what names a firm and not a person, its role addresses
  (`office@`) and the phone numbers it publishes as a `tel:` link or in its schema.org data,
  and mask the rest. A sole trader's number is personal data even so. `mailto:` / `tel:` links are never followed. The
  security-headers actor keeps cookie names and flags only, never cookie values.

### 2. Copyright
- **Permitted:** data for analytics, comparison, or text/data mining (TDM); using works
  under their license, with attribution.
- **Risky:** copying unique content (whole articles, image databases) and republishing it
  as your own.
- **ww-scraper:** every item of `media-collector` carries its `license` (a file without one is not taken), `license_url`
  and `author` where the source gives them, and a line of `attribution` made of them; every record of `places` carries
  its ODbL attribution. So downstream use can honor the terms. Every other item carries the
  address of the page it was read from. That a page can be read does not make its text yours to republish.
- A run can declare its `purpose` (search, AI input, AI training, text and data
  mining). Pages whose published signals rule that use out (Content-Usage, Content-Signal,
  TDMRep, `noai`, robots.txt groups for AI crawlers) are dropped in the crawler and listed
  with the evidence. Silence is reported as `unknown`, never as consent. See
  [docs/usage-signals.md](docs/usage-signals.md).

### 3. Terms of Service / robots.txt
- **Permitted:** sources that allow automated access, or do not disallow it in
  `robots.txt`.
- **Risky:** ignoring a platform's ToS that forbids scraping (e.g. LinkedIn, Meta) -
  account/IP bans or civil suits.
- **ww-scraper:** uses official APIs, and every page fetch goes through
  `PoliteCrawler`, which checks robots.txt for the origin of **every redirect hop**
  before requesting it. There is no option to skip robots.txt. The only addresses it is not asked about are the
  official APIs of `media-collector` (Openverse, Wikimedia Commons, Pexels, The Met), which are made for programs
  and have terms of their own; the image files they name are checked. robots.txt is asked about a path as it is
  written and as a server reads it, and the stricter answer counts. One that answers 401, 403 or 451 means "everything
  disallowed"; one that cannot be read (5xx, 408, 425, 429, network error) means the host is skipped.
  The same holds for a page that is opened in a browser (`render`). Before a redirect, a script, a `<meta refresh>` or
  a click takes the browser to another page, the robots.txt of that page is asked, and when it says no the browser stays
  where it is. What a page loads (scripts, styles, data, frames) obeys each robots.txt the run has read, that of the
  page's own site first of all; the robots.txt of other hosts, a CDN for example, is not asked for these.
  What a page marked `noindex` says is not stored (meta robots or `X-Robots-Tag`, before or after its scripts ran). The
  crawler keeps it from the actor, whichever that is, lists the address in the run's `EXCLUDED` record and goes on to the
  pages it links to; `nofollow` pages are not expanded. Four actors get such pages: `seo-audit`, `link-checker` and
  `usage-rights`, whose reports say of a page whether it is marked, how it is built or where it links to, and `read-page`,
  which reads single pages somebody names, for that reader, and says `noindex` in the item (with `purpose: search` it leaves
  them out). An actor of your own gets them only when it sets `reads_noindex`. Any page-based source
  **must** pass these checks before fetching, and a source whose operator forbids automated
  access is simply **not added** (for example, a site returning `403 "automated access
  blocked"` is left out rather than worked around). ww-scraper does not collect from
  ToS-protected, login-gated platforms.

### 4. Server stability
- **Permitted:** collecting with intervals/rate limits that don't burden the target.
- **Risky:** aggressive collection that slows or hangs the site (can be treated as
  DoS/DDoS).
- **ww-scraper:** `make_session()` returns a `PoliteSession` that enforces a per-host minimum
  interval between requests. No source can hammer a host, and the limit is a parameter,
  not a promise.
- One request at a time, or up to 16 with `maxConcurrency`; the interval between two requests to one host stays the
  same, also over several runs of one process. It has a floor of 0.5 s (only
  loopback test hosts under the explicit test switch may go lower) and is raised by
  robots.txt `Crawl-delay` (capped at 30 s). The interval belongs to the name of a host: two names that lead to one
  server are two hosts here, as they are for its robots.txt.
- 429 and 5xx responses are retried with backoff that honours `Retry-After`. If a server asks to wait longer than 30 s,
  nothing more is sent to it before that time is over, by no run of the process: the run goes on with other hosts and
  lists what it did not ask for. This holds for every request, those for robots.txt, image files and APIs included.
- Runs are bounded by `maxPages`, `maxDepth`, `maxRequests` and `maxBytes` (robots.txt and redirects count), and every
  response has a limit of bytes and of time, from the first byte of its headers to the last one behind its body.
- A page in a browser waits for its turn like any other, and so does each page it leads on to, ten at most. All that it
  loads counts in `maxRequests` and `maxBytes`, which end it at once. Images are loaded only for a picture of the page;
  beacons, prefetched pages and service workers are never sent for.

### 5. No human-impersonation / anti-bot evasion (hard line)
- **Risky pattern:** bots configured to look like real people - spoofed browser headers,
  simulated mouse movement, **rotating residential IPs / proxies** - to defeat anti-bot
  systems (Cloudflare, CAPTCHA).
- **ww-scraper:** does **none** of this, by design. No residential/rotating proxies, no
  identity rotation, no CAPTCHA solving, no headless-browser evasion. ww-scraper identifies
  itself honestly in its `User-Agent` (with a contact URL) and backs off when limited.
  This is the single line that separates a collector you can run in the open from one you
  cannot.

### 6. Network safety (SSRF) and local services
- Every request and every redirect hop is checked: http(s) only, no credentials in
  URLs, and any address that is not globally routable unicast (`not is_global` or
  multicast: private, CGNAT, loopback, link-local, benchmarking, reserved...) is
  refused (with redundant is_private/is_reserved/is_link_local/is_unspecified checks),
  including IPv4 embedded in IPv6 (IPv4-compatible ::/96, IPv4-mapped, IPv4-translated
  ::ffff:0:0:0/96, 6to4, Teredo, NAT64
  64:ff9b::/96 and 64:ff9b:1::/48), which gets the same policy. The binding check happens at connect time (`PinnedAdapter`):
  the host is resolved once, ALL addresses are validated, the socket is opened to the
  validated IP with the original Host header and TLS SNI, and the peer address is
  re-checked, so a DNS answer that changes after the early check (rebinding) cannot
  reach an internal address. These sessions do not use environment proxies. Loopback IPs (127.0.0.1, ::1) are reachable only with the
  explicit test switch (`allow_loopback` / `--allow-loopback`), never by default, and
  the switch never opens other private ranges or names such as `localhost`.
- The browser of `render` has one way out: a proxy on the loopback address that resolves and validates addresses in the
  same way, and connects only to hosts that the page asked for. What Chrome sends to its maker on every start is refused.
- Sitemaps are read without an XML parser, in one linear pass over tag boundaries (no
  backtracking regex, so hostile input cannot cause super-linear work); documents with
  DOCTYPE/ENTITY declarations are refused (no XXE, no entity expansion); size is capped
  at 50 MB, also after gzip.
- The local API binds to a loopback IP only and always requires a Bearer token
  (`--token`, `WW_SCRAPER_API_TOKEN`, or a random one printed once at start; only an
  explicit `--no-auth` disables it), compared in constant time. It rejects non-loopback
  `Host` headers (DNS rebinding) and non-loopback `Origin` headers (browser CSRF),
  accepts POST bodies only as `application/json`, and serves stored records with
  `Content-Security-Policy: sandbox` and `nosniff`.
- Webhooks go only to allowlisted hosts (`WW_SCRAPER_WEBHOOK_HOSTS`), over HTTPS, without
  redirects, signed with HMAC-SHA256 (`WW_SCRAPER_WEBHOOK_SECRET`).
- `ww-scraper schedule` prints cron/launchd entries; it never installs persistence.

### 7. Out of scope by decision
No residential or rotating proxies, no identity rotation, no CAPTCHA solving, no
anti-bot evasion, no multi-tenant hosting, no always-on endpoint for agents. The MCP server is started by the
program that uses it, talks to it over stdin and stdout, caps every run and obeys every rule above.

## Summary

ww-scraper trades reach for trust: it will not touch a source that forbids automated access,
will not impersonate a human, and will not overload a server - and in return it produces
data you can actually use and publish without a terms-of-service fight.
