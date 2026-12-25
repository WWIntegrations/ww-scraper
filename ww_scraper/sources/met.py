"""The Metropolitan Museum of Art - Open Access API. CC0 public-domain artworks, no key.

Two-step official API: a search returns object IDs; each object carries its image and
attribution. Only public-domain (CC0) objects that actually have an image are returned -
museum-grade reference material you can use freely.
"""
from __future__ import annotations

import requests

from ..models import Resource
from .base import ask, read_all

# /v1/search was retired on 2026-10-01 (HTTP 410); v1.1 is paginated with limit and offset
SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
OBJECT = "https://collectionapi.metmuseum.org/public/collection/v1/objects/"


class Met:
    name = "met"
    allow_hosts = frozenset({"metmuseum.org"})       # images. sends to images2. since 2026-12
    api_hosts = frozenset({"collectionapi.metmuseum.org"})

    def search(self, session: requests.Session, query: str, limit: int) -> list[Resource]:
        want = max(1, min(int(limit) * 3, 60))     # not every hit is public domain
        ids = (ask(session, SEARCH, {"q": query, "hasImages": "true", "limit": want, "offset": 0}).get("objectIDs") or [])[:want]
        return read_all(ids, lambda oid: self._read(ask(session, OBJECT + str(oid))), limit)

    def _read(self, o: dict):
        if not o.get("isPublicDomain") or not o.get("primaryImage"):
            return None
        return Resource(
            source=self.name,
            title=o.get("title", ""),
            page=o.get("objectURL", ""),
            url=o.get("primaryImageSmall") or o.get("primaryImage", ""),
            thumbnail=o.get("primaryImageSmall", ""),
            author=o.get("artistDisplayName", ""),
            license="CC0 (Public Domain)",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            description=o.get("objectDate", ""),
            tags=[t for t in (o.get("department"), o.get("classification")) if t],
        )
