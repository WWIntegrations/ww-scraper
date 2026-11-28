# The CLI (trafilatura --crawl) stops after 30 pages, so the whole site needs the Python API.
import json
import os

from trafilatura import extract, fetch_url
from trafilatura.settings import use_config
from trafilatura.spider import focused_crawler

cfg = use_config()
cfg.set("DEFAULT", "SLEEP_TIME", "0")          # default 5 s between requests
cfg.set("DEFAULT", "SSRF_PROTECTION", "off")   # on by default; it also blocks 127.0.0.1
todo, known = focused_crawler(os.environ["BENCH_START"], max_seen_urls=1000,
                              max_known_urls=100000, config=cfg)
with open(os.environ["BENCH_OUT"], "w") as out:
    for url in sorted(known):
        doc = extract(fetch_url(url, config=cfg), url=url, output_format="json",
                      with_metadata=True, config=cfg)
        if doc:
            d = json.loads(doc)
            out.write(json.dumps({"url": url, "title": d.get("title"), "text": d.get("text")}) + "\n")
