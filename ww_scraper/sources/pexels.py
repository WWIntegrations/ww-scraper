"""Pexels source - api.pexels.com. Requires PEXELS_API_KEY in the environment.

Photos come under the Pexels License (free to use; attribution appreciated). The key is
read from the environment only - never hard-coded. With no key set, this source yields
nothing instead of erroring, so a key-less install still works with the other sources.
"""
from __future__ import annotations

import os

import requests

from ..models import Resource
from .base import ask, read_all

API = "https://api.pexels.com/v1/search"


class Pexels:
    name = "pexels"
    allow_hosts = frozenset({"pexels.com"})
    api_hosts = frozenset({"api.pexels.com"})

    def unavailable(self):
        """Why this source cannot run now, or None."""
        return None if os.environ.get("PEXELS_API_KEY") else "PEXELS_API_KEY is not set"

    def search(self, session: requests.Session, query: str, limit: int) -> list[Resource]:
        key = os.environ.get("PEXELS_API_KEY")
        if not key:
            return []
        found = ask(session, API, {"query": query, "per_page": max(1, min(int(limit), 80))}, headers={"Authorization": key})
        return read_all(found.get("photos"), self._read, limit)

    def _read(self, ph: dict):
        src = ph.get("src") or {}
        return Resource(
            source=self.name,
            title=ph.get("alt") or f"Photo by {ph.get('photographer', '')}".strip(),
            page=ph.get("url") or "",
            url=src.get("large") or src.get("medium") or src.get("original") or "",
            thumbnail=src.get("medium") or src.get("small") or "",
            author=ph.get("photographer") or "",
            author_url=ph.get("photographer_url") or "",
            license="Pexels License",
            license_url="https://www.pexels.com/license/",
        )
