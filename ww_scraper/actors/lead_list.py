"""lead-list: businesses from OpenStreetMap (`places`) joined with the contact channels each
one publishes on its own website (`contact-details`), as one record per business.

It runs the two actors through ctx.call_actor(), so every rule of both applies unchanged:
Overpass instances that allow API use, robots.txt and rate limits on every website, and
the field-aware GDPR policy of contact-details (role addresses kept, personal addresses
and phones from running text masked unless redactPii is off).

Leads are stored in the order of the places, as soon as the websites of the next ones are read; a run that
is stopped keeps those.
"""
from __future__ import annotations

import collections

from ..actor import MIN_INTERVAL, REDACT, Actor
from ..address import no_start
from ..schema import INT, NUM_OR_NULL, OBJ, STR, STR_OR_NULL, STRS, shape
from .places import ATTRIBUTION, CATEGORIES

CHUNK = 100                      # contact-details takes up to 100 start URLs per run


def _address(p: dict):
    street = " ".join(x for x in (p.get("street"), p.get("houseNumber")) if x)
    town = " ".join(x for x in (p.get("postcode"), p.get("city")) if x)
    return ", ".join(x for x in (street, town) if x) or None


def _site_key(url) -> str:
    return (url or "").strip().rstrip("/").lower()


def _site(p: dict) -> str:
    """The website of a place; many are written without https://."""
    site = (p.get("website") or "").strip()
    return "https://" + site if site and "://" not in site else site


def _lead(p: dict, c: dict, places_run_id: str) -> dict:
    """A place and what contact-details found on its website."""
    phones = [x["number"] for x in c.get("phones", []) if x.get("number")]
    if p.get("phone") and p["phone"] != "[phone]" and p["phone"] not in phones:
        phones.insert(0, p["phone"])
    emails = [x["address"] for x in c.get("emails", []) if x.get("address")]
    if p.get("email") and "[email]" not in p["email"] and p["email"] not in emails:
        emails.insert(0, p["email"])
    lead = {
        "name": p.get("name") or c.get("organization"), "category": p.get("category"),
        "address": _address(p) or c.get("address"), "website": p.get("website"),
        "emails": emails, "phones": phones, "socialProfiles": c.get("socialProfiles") or {},
        "vatId": c.get("vatId"), "openingHours": p.get("openingHours"),
        "lat": p.get("lat"), "lon": p.get("lon"),
        "source": {"osmUrl": p.get("osmUrl"), "license": p.get("license") or ATTRIBUTION,
                   "pagesRead": c.get("pagesRead") or [], "placesRunId": places_run_id},
    }
    if "maskedPersonalEmails" in c:
        lead["maskedPersonalEmails"] = c["maskedPersonalEmails"]
        lead["maskedTextPhones"] = c.get("maskedTextPhones", 0)
    return lead


class LeadList(Actor):
    name = "lead-list"
    dataset_schema = {
        "fields": shape("name category address website emails phones socialProfiles source",
                        name=STR_OR_NULL, category=STR_OR_NULL, address=STR_OR_NULL, website=STR_OR_NULL, emails=STRS,
                        phones=STRS, socialProfiles=OBJ, vatId=STR_OR_NULL, openingHours=STR_OR_NULL,
                        lat=NUM_OR_NULL, lon=NUM_OR_NULL, maskedPersonalEmails=INT, maskedTextPhones=INT,
                        source=shape("osmUrl license pagesRead placesRunId", osmUrl=STR, license=STR, pagesRead=STRS,
                                     placesRunId=STR)),
        "views": {"spreadsheet": {"title": "Spreadsheet", "flatten": True,
                                  "fields": ["name", "category", "address", "website", "emails", "phones",
                                             "socialProfiles.linkedin", "socialProfiles.facebook",
                                             "socialProfiles.instagram", "source.osmUrl"]}},
    }
    kv_schema = {"collections": {"summary": {"key": "OUTPUT", "contentTypes": ["application/json"],
                                             "jsonSchema": {"type": "object", "required": ["leads", "attribution"]}}}}
    output_schema = {
        "items": {"title": "Leads", "template": "/v2/datasets/{defaultDatasetId}/items"},
        "spreadsheet": {"title": "Leads (CSV)", "template": "/v2/datasets/{defaultDatasetId}/items?view=spreadsheet&format=csv"},
        "summary": {"title": "Summary (OUTPUT)", "template": "/v2/key-value-stores/{defaultKeyValueStoreId}/records/OUTPUT"},
    }
    title = "Lead List (places + contact details)"
    description = ("Businesses by category and area from OpenStreetMap, each joined with the e-mails, "
                   "phones and social profiles it publishes on its own website. Role contacts kept, "
                   "personal ones masked by default (GDPR).")
    input_schema = {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": [""] + sorted(CATEGORIES), "default": "",
                         "description": "A ready category, or leave empty and give tags"},
            "tags": {"type": "array", "items": {"type": "string"}, "default": [], "maxItems": 10},
            "city": {"type": "string", "default": "", "maxLength": 100},
            "lat": {"type": "number", "minimum": -90, "maximum": 90},
            "lon": {"type": "number", "minimum": -180, "maximum": 180},
            "radiusMeters": {"type": "integer", "default": 2000, "minimum": 50, "maximum": 50000},
            "bbox": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
            "maxResults": {"type": "integer", "default": 200, "minimum": 1, "maximum": 2000,
                           "description": "Places to read from OpenStreetMap"},
            "onlyWithWebsite": {"type": "boolean", "default": True,
                                "description": "Leave out places that list no website"},
            "maxPagesPerSite": {"type": "integer", "default": 4, "minimum": 1, "maximum": 20},
            "endpoint": {"type": "string", "default": "",
                         "description": "An Overpass API instance that allows automated use"},
            "osmFile": {"type": "string", "default": "", "maxLength": 200,
                        "description": "Local extract (*.osm.pbf in WW_SCRAPER_OSM_DIR) instead of Overpass"},
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    def run(self, ctx):
        inp = ctx.input
        area = {k: inp[k] for k in ("category", "tags", "city", "radiusMeters", "endpoint", "osmFile")
                if k in inp}
        area.update({k: inp[k] for k in ("lat", "lon", "bbox") if inp.get(k) is not None})
        common = {"minIntervalSecs": inp["minIntervalSecs"], "redactPii": inp["redactPii"]}
        ctx.set_status_message("reading places from OpenStreetMap")
        most = {"maxItems": ctx.budgets["maxItems"]} if "maxItems" in ctx.budgets else None     # a place is a lead
        places_run = ctx.call_actor("places", dict(area, **common, maxResults=inp["maxResults"],
                                                   onlyWithWebsite=inp["onlyWithWebsite"]), options=most)
        if places_run["status"] != "SUCCEEDED":
            raise RuntimeError(f"places run {places_run['id']} {places_run['status']}: "
                               f"{places_run.get('statusMessage')}")
        places = ctx.storage.dataset(places_run["defaultDatasetId"]).items()
        sites: dict = {}                    # as _site_key() has it -> the address to read
        for site in filter(None, map(_site, places)):
            if no_start(site):
                ctx.record_failure(site, no_start(site))            # the place is a lead without contacts
            else:
                sites.setdefault(_site_key(site), site)
        batches = [list(sites.values())[i:i + CHUNK] for i in range(0, len(sites), CHUNK)]
        contacts: dict = {}
        waiting = collections.deque(places)

        def store(everything: bool) -> None:
            """The next places, as far as their websites are read; everything: also those that no run has read."""
            leads = []
            while waiting:
                key = _site_key(_site(waiting[0]))
                if key in sites and key not in contacts and not everything:
                    break
                leads.append(_lead(waiting.popleft(), contacts.get(key, {}), places_run["id"]))
            ctx.push_data(leads)

        strict = ctx.redact
        ctx.redact = False                  # both actors already applied their own policies
        try:
            store(False)
            for i, batch in enumerate(batches):
                ctx.set_status_message(f"{len(places)} places, reading contacts of sites "
                                       f"{i * CHUNK + 1}-{i * CHUNK + len(batch)} of {len(sites)}")
                before = len(ctx.called)
                try:
                    ctx.call_actor("contact-details", dict(common, startUrls=batch, maxPagesPerSite=inp["maxPagesPerSite"]))
                finally:                    # what it has read before this run was to stop counts as well
                    for run in ctx.called[before:]:
                        if run["status"] != "SUCCEEDED":
                            ctx.log.warning(f"contact-details run {run['id']} {run['status']}: {run.get('statusMessage')}")
                        contacts.update((_site_key(c.get("startUrl")), c)
                                        for c in ctx.storage.dataset(run["defaultDatasetId"]).iter_items())
                    store(False)
            store(True)
        finally:
            ctx.redact = strict
            leads = ctx.dataset.items()
            with_email = sum(bool(x["emails"]) for x in leads)
            ctx.set_status_message(f"{len(leads)} leads, {with_email} with an e-mail")
            ctx.set_value("OUTPUT", {
                "leads": len(leads), "withWebsite": sum(bool(x["website"]) for x in leads), "withEmail": with_email,
                "withPhone": sum(bool(x["phones"]) for x in leads), "withSocial": sum(bool(x["socialProfiles"]) for x in leads),
                "placesRunId": places_run["id"], "contactRunIds": [run["id"] for run in ctx.called[1:]],
                "attribution": ATTRIBUTION})
