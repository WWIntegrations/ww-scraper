"""events: concerts, conferences, meetups and other events a site publishes as
schema.org Event data (the markup event listings and search use). One item per event with
dates, status, attendance mode, place and address, organizer, performers and the cheapest
offer; past events can be left out. Records missing what event rich results need are
flagged in `issues`.
"""
from __future__ import annotations

import datetime

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor)
from ..schema import INT_OR_NULL, NUM_OR_NULL, STR, STR_OR_NULL, STRS, shape
from ..schema_types import type_names
from ._api import first, html_to_text, plain
from ._schema_org import Once, by_page, date, days, odd_dates, things
from .product_catalog import _enum, _name, _offer, _url

EVENT_TYPES = {"EventSeries", "CourseInstance", "Festival", "Hackathon"}       # beside those named ...Event


def is_event(names) -> bool:
    return any(t in EVENT_TYPES or t.endswith("Event") and t[0].isupper() for t in names)


def _address(a):
    """(text, locality, country) from a PostalAddress or a plain string."""
    a = plain(a)
    if not isinstance(a, dict):
        return _name(a), None, None
    parts = [_name(a.get(k)) for k in ("streetAddress", "postalCode", "addressLocality", "addressRegion", "addressCountry")]
    return ", ".join(filter(None, parts)) or None, parts[2], parts[4]


def _location(v, page_url: str) -> dict:
    places = v if isinstance(v, list) else [v] if v else []
    physical = next((p for p in places if isinstance(p, dict) and "VirtualLocation" not in type_names(p)), None)
    virtual = next((p for p in places if isinstance(p, dict) and "VirtualLocation" in type_names(p)), None)
    if physical is None and places and isinstance(places[0], str):
        physical = {"name": places[0]}
    out = {"name": None, "address": None, "locality": None, "country": None, "latitude": None,
           "longitude": None, "onlineUrl": _url(virtual.get("url"), page_url) if virtual else None}
    if physical:
        out["name"] = _name(physical.get("name"))
        out["address"], out["locality"], out["country"] = _address(physical.get("address"))
        geo = plain(physical.get("geo"))
        for key in ("latitude", "longitude") if isinstance(geo, dict) else ():
            try:
                degrees = float(plain(geo.get(key)))
            except (TypeError, ValueError, OverflowError):
                continue
            out[key] = degrees if abs(degrees) <= 180 else None         # also for NaN
    return out


def _names(v) -> list:
    items = v if isinstance(v, list) else [v] if v else []
    return [n for n in (_name(x) for x in items) if isinstance(n, str) and n.strip()]


def event(obj: dict, page_url: str) -> dict:
    price, lo, hi, cur, avail, _cond, _valid, count = _offer(obj.get("offers"))
    offers = obj.get("offers")
    first_offer = offers[0] if isinstance(offers, list) and offers else offers if isinstance(offers, dict) else {}
    rec = {
        "name": _name(obj.get("name")),
        "type": next((t for t in type_names(obj) if is_event([t])), "Event"),
        "url": first(_url(obj.get("url"), page_url), page_url), "pageUrl": page_url,
        "startDate": date(obj.get("startDate")), "endDate": date(obj.get("endDate")),
        "status": _enum(obj.get("eventStatus")),
        "attendanceMode": _enum(obj.get("eventAttendanceMode")),
        "location": _location(obj.get("location"), page_url),
        "organizer": _name(obj.get("organizer")),
        "performers": _names(obj.get("performer")),
        "price": price, "lowPrice": lo, "highPrice": hi, "currency": cur, "availability": avail,
        "offerCount": count,
        "ticketUrl": _url(first_offer.get("url"), page_url) if isinstance(first_offer, dict) else None,
        "image": _url(obj.get("image"), page_url),
        "description": html_to_text(plain(obj.get("description")), limit=1500) or None,
    }
    issues = []
    if not rec["name"]:
        issues.append("no name")
    if not rec["startDate"]:
        issues.append("no startDate")
    if not (rec["location"]["name"] or rec["location"]["address"] or rec["location"]["onlineUrl"]):
        issues.append("no location")
    start, end = days(rec["startDate"]), days(rec["endDate"])
    if start and end and end[1] < start[0]:
        issues.append("endDate before startDate")
    if not rec["image"]:
        issues.append("no image")
    rec["issues"] = issues + odd_dates(rec, "startDate", "endDate")
    return rec


def is_past(rec: dict, today: str) -> bool:
    """Whatever day its dates may mean, it is over. An event with a date that cannot be read may still be to come."""
    read = [days(rec[key]) for key in ("startDate", "endDate") if rec[key]]
    return bool(read) and all(day is not None and day[1] < today for day in read)


def _row(rec: dict) -> tuple:
    """The key of an event for ctx.first_time(), and its record."""
    key = [rec["name"], rec["startDate"], rec["location"]["name"] or rec["location"]["address"]]
    return [key if rec["name"] and rec["startDate"] else [*key, rec["url"]]], rec


class Events(Actor):
    name = "events"
    title = "Events"
    description = ("Concerts, conferences and meetups from the schema.org Event data a site publishes: "
                   "dates, place, organizer, tickets; past events can be skipped.")
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPages": {"type": "integer", "default": 100, "minimum": 1, "maximum": 20000},
            "maxDepth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 20},
            "upcomingOnly": {"type": "boolean", "default": True,
                             "description": "Leave out events that ended before today"},
            "includeGlobs": {"type": "array", "items": {"type": "string"}, "default": []},
            "excludeGlobs": {"type": "array", "items": {"type": "string"},
                             "default": ["*/login*", "*/account*", "*/cart*", "*/koszyk*"]},
            "everyAddress": EVERY_ADDRESS,
            "minIntervalSecs": MIN_INTERVAL,
            "maxConcurrency": CONCURRENCY,
            "autoscaleConcurrency": AUTOSCALE,
            "render": RENDER,
            "waitForSelector": WAIT_FOR,
            "browserActions": BROWSER_ACTIONS,
            "redactPii": REDACT,
        },
    }
    dataset_schema = {
        "fields": shape("name startDate location issues",
                      name=STR_OR_NULL, type=STR, url=STR, pageUrl=STR, startDate=STR_OR_NULL, endDate=STR_OR_NULL,
                      status=STR_OR_NULL, attendanceMode=STR_OR_NULL,
                      location=shape("name address locality country latitude longitude onlineUrl",
                                   name=STR_OR_NULL, address=STR_OR_NULL, locality=STR_OR_NULL, country=STR_OR_NULL,
                                   latitude=NUM_OR_NULL, longitude=NUM_OR_NULL, onlineUrl=STR_OR_NULL),
                      organizer=STR_OR_NULL, performers=STRS, price=NUM_OR_NULL, lowPrice=NUM_OR_NULL,
                      highPrice=NUM_OR_NULL, currency=STR_OR_NULL, availability=STR_OR_NULL, offerCount=INT_OR_NULL,
                      ticketUrl=STR_OR_NULL, image=STR_OR_NULL, description=STR_OR_NULL, issues=STRS),
        "views": {"overview": {"title": "Overview", "fields": ["startDate", "name", "location.name",
                                                                "location.locality", "price", "currency", "url"]}},
    }

    def run(self, ctx):
        inp = ctx.input
        today = datetime.date.today().isoformat()
        count = ctx.counts(pages=0, events=0, onlyInLists=0, skippedPast=0, duplicates=0, leftOut=0, withIssues=0)

        def store(found) -> int:
            items = [rec for rec in found if not (inp["upcomingOnly"] and is_past(rec, today))]
            stored = ctx.push_data(items)
            count.add(events=stored, skippedPast=len(found) - len(items), withIssues=sum(bool(rec["issues"]) for rec in items))
            return stored

        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            count.add(pages=1)
            page = res.final_url or req["url"]
            once.page(by_page(things(doc.jsonld, is_event), lambda obj: [_row(event(obj, page))], page), (page, req["url"]))

        with Once(ctx, count, store) as once:
            ctx.crawler().crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"],
                                include=inp["includeGlobs"] or None, exclude=inp["excludeGlobs"] or None)
