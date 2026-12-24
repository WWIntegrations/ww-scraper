"""Source contract. Every adapter asks an official API, and declares the hosts its assets may legitimately
live on (used as the SSRF allowlist during live verification)."""
from __future__ import annotations

import json
import time
from typing import Protocol, runtime_checkable

import requests

from ..compliance import let_go, pieces
from ..models import Resource

_BUSY = (429, 502, 503, 504)
MOST = 16 * 1024 * 1024          # bytes of one answer


@runtime_checkable
class Source(Protocol):
    name: str
    allow_hosts: frozenset  # hosts verify.py will permit for this source's assets
    api_hosts: frozenset    # of these the official API: used under its own terms; robots.txt decides about the rest

    def search(self, session: requests.Session, query: str, limit: int) -> list[Resource]:
        """Return up to `limit` candidate Resources (unverified)."""
        ...


def ask(session, url: str, params=None, *, timeout: float = 30, pause: float = 5, **how) -> dict:
    """The JSON object an official API answers with. One that is too busy, by its status or by what it says, is
    asked once more after a pause; after that its error stands, and is reported for the source."""
    for last in (False, True):
        r = session.get(url, params=params, timeout=timeout, stream=True, **how)
        try:
            if r.status_code not in _BUSY or last:
                r.raise_for_status()
                data = _json(r)
                if not (error := data.get("error")):
                    return data
                if isinstance(error, dict):
                    error = ": ".join(str(error[k]) for k in ("code", "info", "message") if error.get(k))
                if last or "busy" not in str(error):              # MediaWiki says so with status 200
                    raise RuntimeError(f"the API says {str(error)[:200]}")
        finally:
            let_go(r)
        limiter = getattr(session, "limiter", None)
        (limiter.nap if limiter else time.sleep)(pause)


def _json(resp) -> dict:
    raw = bytearray()
    for piece in pieces(resp, 64 * 1024, MOST):
        raw += piece
        if len(raw) > MOST:
            raise RuntimeError(f"the API answered with more than {MOST >> 20} MB")
    try:
        data = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise RuntimeError("the API answered with something else than JSON") from None
    if not isinstance(data, dict):
        raise RuntimeError("the API answered with something else than an object")
    return data


def read_all(records, read, limit: int) -> list:
    """What read(record) makes of the records of an answer, None left out, at most limit. A record that cannot be
    read costs only itself; when that is every one of them, the API is not what it was, and says so."""
    out, read_ones, odd = [], 0, None
    for record in records or ():
        if len(out) >= limit:
            break
        try:
            item = read(record)
        except Exception as e:  # noqa: BLE001
            odd = e
            continue
        read_ones += 1
        if item is not None:
            out.append(item)
    if odd is not None and not read_ones:
        raise RuntimeError(f"none of its records can be read ({type(odd).__name__}: {str(odd)[:200]})")
    return out


def notes(report: dict) -> list:
    """What a search has to say besides its items, a line each: sources that failed or were left out, files not taken."""
    lines = []
    for name, r in report.items():
        for word, why in (("failed", r.get("error")), ("skipped", r.get("skipped"))):
            if why:
                lines.append(f"{name}: {word}: {why}")
        lines += [f"{name}: {n} of {r['found']} not taken: {why}" for why, n in r.get("refused", {}).items()]
    return lines
