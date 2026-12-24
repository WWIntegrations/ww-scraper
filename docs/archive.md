# Archive, replay, verify

A run with `--archive` keeps every page as the server sent it. From that copy the same run can be
done again without the network, and anybody who has the root hash can check that the files
are still the ones the run wrote.

```bash
ww-scraper run website-content-crawler --archive --input '{"startUrls": ["https://example.com/"]}'
ww-scraper replay <run-id>                               # again from the archive, items compared
ww-scraper replay <run-id> --input '{"maxPages": 20}'    # with another setting, on the same pages
ww-scraper verify <run-id> --root <root-hash>            # are these the files the run wrote?
```

The run record of the bundled test site, archived, ends with:

```json
"archive": {"records": 9, "bytes": 5120, "complete": true,
            "root": "9100ea70865608c07c40db77c6317c3b3cba7d8bca31940f976a0aa96e6ed439"}
```

and its replay, with the site switched off, with:

```json
"notArchived": 0, "noindexPages": 1, "same": 3, "changed": [], "onlyBefore": 0, "onlyAfter": 0
```

It is off by default. In the API and in tasks it is the run option `archive`.

## What is kept

`<storage>/archives/<run-id>/`:

| File | Content |
|---|---|
| `run.warc.gz` | WARC 1.1, one gzip member per record: every response, redirects included, errors, robots.txt as read; of a page in a browser also the HTML after its scripts, how much it asked for and the page a script led on to |
| `index.jsonl` | one line per record: URL, type, offset, length, date |
| `manifest.json` | SHA-256 of the archive, the dataset and the key-value store (input included), and one root hash over them |

The WARC file follows ISO 28500, so other tools read it. `warcio check` confirms the digest of every record.

Not kept, with the reason in the record: the body of a page whose usage signals ruled out the
run's `purpose`, the body of a `noindex` page or file, and the values of cookies. Where such a page
links to is noted, so a replay finds the pages behind it. XML and JSON
(sitemaps, feeds) are kept also with a `noindex` header, because a run reads them for addresses.
Secret inputs are masked in addresses, headers and notes.

**The archived pages are not masked.** `redactPii` works on what a run stores in its dataset. A page as
served contains whatever the server put in it, so an archive of pages with personal data is personal data.
The run says so in its log.

## Replay

A replay runs the same actor with the same input against the archive. It opens no connection and no browser: a URL
that is not in the archive fails with a message, and is counted in `notArchived`. An actor that asks the
network directly instead of through `ctx.crawler()` fails too. A replay sends no webhooks and does not append
to named datasets.

What earlier runs left for a run is in its archive as well: the snapshot of a `change-monitor`, the postings that
a `watchName` knew. A replay begins from that copy and leaves the ones in use alone, so it finds the
same changes and the same new postings, today and in a year. An actor of your own names such records in
`memory()`.

It counts the items that are the same, changed, only in the run and only in the replay, and exits 1
when they differ. That makes it a test for a new version of an actor, a new recipe or a new version
of ww-scraper, on real pages, with nothing asked of the site again.

`media-collector` and `screenshot` cannot be replayed: their result depends on more than the pages. The same
holds for a run that starts them, such as a `pipeline`.

## Verify

`verify` hashes the files again and compares them with the manifest, then the manifest with the root you
pass. The root is in the run record (`archive.root`). Keep it somewhere else: next to
the files it proves nothing, because whoever can change the files can write a new manifest. A file that was added
to the run or to one it started is a difference too, also in a copy without the record of the run.

It is an integrity check. It does not prove when a page was fetched or that the server sent it.

## Size

An archive stops growing at 1024 MB (`--archive-max-mb N`) or when less than 500 MB of the
disk is free. The run goes on. The run record then says `archive.complete: false` with the reason, `verify`
repeats it, and a replay counts the pages that are missing.

`ww-scraper purge --older-than 30d --archives` deletes the archives and replays of old runs and
keeps their results. A deleted or purged run takes its archive along.
