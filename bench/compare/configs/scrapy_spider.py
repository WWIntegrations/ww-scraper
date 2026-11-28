# scrapy runspider scrapy_spider.py -O items.jsonl
import os

import scrapy


class SiteSpider(scrapy.Spider):
    name = "site"
    start_urls = [os.environ["BENCH_START"]]
    custom_settings = {"DOWNLOAD_TIMEOUT": 10}  # the metadata address never answers

    def parse(self, response):
        yield {"url": response.url, "title": response.css("title::text").get(),
               "text": " ".join(response.css("main ::text").getall())}
        yield from response.follow_all(css="a", callback=self.parse)
