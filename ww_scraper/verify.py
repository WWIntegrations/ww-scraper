"""Live verification: confirm a Resource's asset is a real, fetchable image.

Fetches with a byte cap and a decompression-bomb guard, following redirects manually so
every hop is checked against the caller-supplied host allowlist (SSRF-safe) and robots.txt.
"""
from __future__ import annotations

import datetime
import io
import re

import requests

from .address import absolute, redirect_target, split
from .compliance import (MAX_BYTES, MAX_CRAWL_DELAY, TIMEOUT, RobotsCache, check_target, host_allowed, let_go,
                         network_reason, pieces)

MAX_PIXELS = 40_000_000  # ~8000x5000; larger decoded area is treated as a bomb

_REDIRECT_CODES = (301, 302, 303, 307, 308)
_TYPE = re.compile(r"[\w.+-]{1,60}/[\w.+-]{1,60}", re.A)


class Files:
    """May a media file be downloaded? The robots.txt of its host decides. The one exception is the official
    API of a source: it is made for programs and used under terms of its own, while the robots.txt of
    such a host is about search engines."""

    def __init__(self, session):
        self.robots = RobotsCache(session, allow_loopback=getattr(session, "allow_loopback", False),
                                  allow_hosts=getattr(session, "allow_hosts", None))
        self.limiter = getattr(session, "limiter", None)
        self.api_hosts = ()          # those of the source whose files are looked at now

    def refusal(self, url: str) -> str:
        """Why not, or "" when it may."""
        host = split(url).hostname or ""
        if host in self.api_hosts:
            return ""
        ok, why = self.robots.allowed(url)
        if self.limiter is not None:
            if ok and (delay := self.robots.get(url).crawl_delay()):
                self.limiter.set_interval(host, max(self.limiter.interval(host), min(delay, MAX_CRAWL_DELAY)))
            if not ok and self.limiter.count is not None:
                self.limiter.count("robotsBlocked", 1)
        return "" if ok else why


class NotTaken(Exception):
    """Why a file is not taken, in a few words."""


def _download(session, url, allowlist, refusal, max_hops=5) -> tuple:
    """(content type, bytes) of an image. Every address on the way there has to be on a host of the
    source, public, and not refused."""
    current = absolute("", url)
    for _ in range(max_hops):
        host = split(current).hostname or "no address"
        if allowlist is not None and not host_allowed(host, allowlist):
            raise NotTaken(f"{host} is not a host of this source")
        why = check_target(current, getattr(session, "allow_loopback", False)) or (refusal(current) if refusal else "")
        if why:
            raise NotTaken(f"{host}: {why}")
        total = 0
        resp = session.get(current, stream=True, allow_redirects=False, timeout=TIMEOUT)
        try:
            if resp.status_code in _REDIRECT_CODES:
                current = redirect_target(current, resp.headers.get("Location", ""))
                continue
            if resp.status_code != 200:
                raise NotTaken(f"{host}: HTTP {resp.status_code}")
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                raise NotTaken(f"{host}: {ctype if _TYPE.fullmatch(ctype) else 'no type'} instead of an image")
            buf = io.BytesIO()
            for chunk in pieces(resp, 64 * 1024, MAX_BYTES):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise NotTaken(f"{host}: larger than {MAX_BYTES >> 20} MB")
                buf.write(chunk)
            return ctype, buf.getvalue()
        finally:
            let_go(resp)
    raise NotTaken("too many redirects")


def verify_resource(session, resource, allowlist=None, refusal=None) -> bool:
    """Confirm the asset is a live, decodable image within size limits; on success fill
    width/height/content_type/verified_at and return True."""
    return not why_not(session, resource, allowlist, refusal)


def why_not(session, resource, allowlist=None, refusal=None) -> str:
    """verify_resource() with the reason: "" when the image is fine. refusal(url): why an address is not to be fetched."""
    from PIL import Image

    url = resource.url or resource.thumbnail
    if not url:
        return "no address"
    try:
        ctype, data = _download(session, url, allowlist, refusal)
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
    except NotTaken as e:
        return str(e)
    except requests.RequestException as e:
        return f"{split(url).hostname}: {network_reason(e)}"
    except Exception:  # noqa: BLE001 - whatever a decoder says about bytes that are no image
        return "not an image that can be read"
    if w <= 0 or h <= 0 or (w * h) > MAX_PIXELS:
        return f"{w} x {h} pixels"
    resource.width, resource.height = w, h
    resource.content_type = ctype
    resource.verified_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ""
