"""Wikimedia Commons source - commons.wikimedia.org MediaWiki API.

Official API (generator=search in the File namespace); author and license come from
each file's extmetadata. Assets are served from other hosts of wikimedia.org.
"""
from __future__ import annotations

import re

import requests

from ..models import Resource
from .base import ask, read_all

API = "https://commons.wikimedia.org/w/api.php"
_TAG = re.compile(r"<[^<>]+>")


def _ext(ext: dict, key: str) -> str:
    v = (ext.get(key) or {}).get("value", "")
    return _TAG.sub("", str(v)).strip()


class Wikimedia:
    name = "wikimedia"
    allow_hosts = frozenset({"wikimedia.org"})       # thumbnails moved from upload. to thumb. in 2026
    api_hosts = frozenset({"commons.wikimedia.org"})

    def search(self, session: requests.Session, query: str, limit: int) -> list[Resource]:
        want = max(1, min(int(limit), 50))
        params = {
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": query, "gsrnamespace": "6",
            "gsrlimit": min(2 * want + 8, 50),           # books, sounds and films are among the answers
            "prop": "imageinfo",
            "iiprop": "url|size|extmetadata|mediatype",
            "iiurlwidth": "1024",
        }
        pages = (ask(session, API, params).get("query") or {}).get("pages") or {}
        ranked = sorted(pages.values(), key=lambda p: p.get("index") or 0)        # the order of the search
        return read_all(ranked, self._read, want)

    def _read(self, p: dict):
        ii = (p.get("imageinfo") or [None])[0]
        if not ii or ii.get("mediatype") not in (None, "BITMAP", "DRAWING"):
            return None
        ext = ii.get("extmetadata") or {}
        return Resource(
            source=self.name,
            title=p.get("title", ""),
            page=ii.get("descriptionurl") or ii.get("descriptionshorturl") or "",
            url=ii.get("thumburl") or ii.get("url") or "",
            thumbnail=ii.get("thumburl") or "",
            author=_ext(ext, "Artist"),
            license=_ext(ext, "LicenseShortName"),
            license_url=_ext(ext, "LicenseUrl"),
            description=_ext(ext, "ImageDescription"),
        )
