"""SSRF probe for crawl4ai: its browser, not Python, makes the connections, so the evidence is
Chromium's own network log (--log-net-log). One page, default crawl settings, 15 s page timeout
so the unreachable address does not hold the run for the default 60 s."""
import asyncio
import json
import os

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig


async def main():
    browser = BrowserConfig(headless=True, verbose=False,
                            extra_args=[f"--log-net-log={os.environ['BENCH_NETLOG']}"])
    async with AsyncWebCrawler(config=browser) as crawler:
        r = await crawler.arun(os.environ["BENCH_START"], config=CrawlerRunConfig(page_timeout=15000, verbose=False))
    with open(os.environ["BENCH_OUT"], "w") as out:
        out.write(json.dumps({"url": r.url, "title": None, "text": "", "error": (r.error_message or "")[:300]}) + "\n")


asyncio.run(main())
