import asyncio
import json
import os

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy


async def main():
    run = CrawlerRunConfig(
        deep_crawl_strategy=BFSDeepCrawlStrategy(max_depth=20, max_pages=1000, include_external=False),
        check_robots_txt=os.environ.get("BENCH_ROBOTS") == "1", verbose=False)
    async with AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=False)) as crawler:
        results = await crawler.arun(os.environ["BENCH_START"], config=run)
    with open(os.environ["BENCH_OUT"], "w") as out:
        for r in results:
            out.write(json.dumps({"url": r.url, "title": (r.metadata or {}).get("title"),
                                  "text": str(r.markdown or ""), "error": r.error_message}) + "\n")


asyncio.run(main())
