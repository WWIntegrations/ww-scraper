# Usage signals

robots.txt answers "may this URL be fetched". Usage signals answer a second question: "what
may the content be used for". ww-scraper always obeys the first. This page describes how it
reads the second, in [`ww_scraper/usage.py`](../ww_scraper/usage.py).

```bash
# what does a site say?
ww-scraper run usage-rights --input '{"startUrls": ["https://example.com/"]}'

# collect pages for a RAG index, without those whose publisher ruled that out
ww-scraper run website-content-crawler --purpose ai-input --input '{"startUrls": ["https://example.com/"]}'

# the strict reading: only pages that publish a permitting signal
ww-scraper run website-content-crawler --purpose ai-train --require-signal --input '...'
```

Pages left out are in the run's `EXCLUDED` record with the statement that decided it. Their
links are still followed, because the signal is about the content.

## What is read

| Signal | Where | `train-ai` | `ai-use` | `search` | `tdm` |
|---|---|---|---|---|---|
| `Content-Usage` | robots.txt group, HTTP header | `train-ai=y/n` | `ai-use=y/n` | `search=y/n` | - |
| `Content-Signal` | robots.txt group, HTTP header | `ai-train=yes/no` | `ai-input=yes/no` | `search=yes/no` | - |
| TDMRep, reservation 1 | `/.well-known/tdmrep.json`, header, meta | disallowed | disallowed | - | disallowed |
| TDMRep, reservation 0 | the same | - | - | - | allowed |
| `noai` | `X-Robots-Tag`, `<meta name="robots">` | disallowed | disallowed | - | - |
| `Disallow` for a named AI crawler | robots.txt | disallowed (GPTBot, CCBot, ...) | disallowed (ChatGPT-User, ...) | - | - |
| Licence links, RSL included | robots.txt, `Link` header, `<link>` | - | - | - | - |

A purpose maps to one column: `ai-train` to `train-ai`, `ai-input` to `ai-use`, `search` to
`search`, `tdm` to `tdm`.

## How conflicts are settled

1. Every use is `allowed`, `disallowed` or `unknown`. Nothing published means `unknown`.
2. Between signals, and between two statements of one signal, a denial wins.
3. In robots.txt only the group that applies to ww-scraper counts. Among rules with a path
   the longest match wins; equal paths are combined, denial first.
4. Inside TDMRep the more specific place wins: meta over header over file. In the file the
   first matching rule counts. A value other than 0 or 1 is no statement.
5. A signal that does not parse is ignored as a whole, as its standard asks.
6. `tdmrep.json` that cannot be read is `unknown`, with a note, not a permission.
7. Only `<head>` is read, so text in the body cannot write a signal. With `render`, the HTML
   the server sent counts as well as the rendered page. When a script leads on to another page,
   that page and its headers are read like one that a redirect leads to.
8. With a purpose set, no conditional requests are sent: a 304 carries no page to read
   signals from.

## Choices that are ours

- The `Disallow` of a named AI crawler counting as a denial is an inference, not a standard:
  the site named a crawler that collects for that use. It never counts as a permission, and
  ww-scraper never sends such a name. The list is `AI_AGENTS` in `usage.py`.
- A TDM reservation also denies `ai-train` and `ai-input`. Both rest on mining the content.

## Limits

- `Content-Usage` is an IETF working group draft (attach-05 and vocab-09, read in December
  2026). The names may change before it becomes an RFC. The draft versions are stored with
  every decision.
- RSL licences are not evaluated. The link is recorded so that a person can read the terms.
- Actors that read an official API see that API's own signals, if it sends any.
- An actor file of your own that calls `ctx.session` directly goes around this check, as it
  goes around robots.txt. Use `ctx.crawler()`.
- `allowed` reports what a publisher stated. It is not a licence and not legal advice.
