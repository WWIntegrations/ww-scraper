"""contact-details: the contact channels an organisation publishes on its own website:
e-mail addresses, phone numbers, social profiles, address, from the home page and the
pages it links as contact, about, imprint or team pages.

GDPR by design. With redactPii on (the default):
- role addresses (info@, kontakt@, biuro@, sales@, ...) are kept: they name a function,
  not a person;
- personal-looking addresses (jan.kowalski@, j.kowalski@) are masked and only counted;
- phone numbers are kept when the organisation published them as a tel: link or in its
  schema.org Organization data, and masked when they only appear in running text (a
  staff member's mobile in a bio is the typical case).
With redactPii off, everything found is returned; that is the operator's legal decision.
"""
from __future__ import annotations

import re
from urllib.parse import unquote

from ..actor import BROWSER_ACTIONS, MIN_INTERVAL, REDACT, RENDER, START_URLS, WAIT_FOR, Actor
from ..address import split
from ..pii import _EMAIL_RE, find_addresses, find_phones, redact_obj
from ..schema import BOOL, INT, OBJ, STR, STR_OR_NULL, STRS, many, shape
from ..schema_types import is_organization_type
from ..storage import MemoryRequestQueue
from ._api import plain
from ._schema_org import things
from .product_catalog import _name, _text

ROLE_LOCALS = {
    "info", "kontakt", "contact", "office", "biuro", "hello", "hi", "hej", "czesc", "sales", "sprzedaz",
    "support", "pomoc", "help", "helpdesk", "service", "serwis", "admin", "administrator", "rodo", "iod",
    "dpo", "privacy", "gdpr", "press", "media", "pr", "marketing", "hr", "jobs", "careers", "kariera",
    "praca", "rekrutacja", "recruitment", "billing", "faktury", "invoice", "invoices", "ksiegowosc",
    "accounting", "finance", "team", "recepcja", "reception", "sekretariat", "zamowienia", "orders",
    "order", "shop", "sklep", "enquiries", "inquiries", "mail", "poczta", "kancelaria", "partners",
    "partner", "partnerships", "business", "biz", "b2b", "export", "legal", "compliance", "security",
    "abuse", "webmaster", "noreply", "no-reply", "newsletter", "events", "rezerwacje", "booking",
    "reservations", "contact-us", "customerservice", "obsluga", "bok", "dział", "dzial", "studio",
}
SOCIAL = {
    "linkedin.com": "linkedin", "facebook.com": "facebook", "instagram.com": "instagram",
    "x.com": "x", "twitter.com": "x", "youtube.com": "youtube", "tiktok.com": "tiktok",
    "github.com": "github", "pinterest.com": "pinterest", "threads.net": "threads",
    "behance.net": "behance", "dribbble.com": "dribbble", "vimeo.com": "vimeo",
}
SKIP_SOCIAL_PATHS = ("/sharer", "/share", "/intent", "/dialog", "/plugins", "/login", "/signup")
DEFAULT_PATTERNS = ["*kontakt*", "*contact*", "*about*", "*o-nas*", "*o-firmie*", "*impressum*",
                    "*imprint*", "*team*", "*zespol*", "*zespół*", "*company*", "*firma*"]


def is_role_address(addr: str) -> bool:
    local = addr.split("@", 1)[0].lower()
    base = re.split(r"[+]", local)[0]
    if base in ROLE_LOCALS:
        return True
    return any(base.startswith(r + sep) or base.endswith(sep + r) for r in ROLE_LOCALS for sep in ".-_")


def social_profile(url: str):
    p = split(url)
    host = (p.hostname or "").lower().removeprefix("www.").removeprefix("m.").removeprefix("pl.")
    net = SOCIAL.get(host)
    if not net or len(p.path.strip("/")) == 0 or p.path.lower().startswith(SKIP_SOCIAL_PATHS):
        return None
    return net, f"https://{host}{p.path.rstrip('/')}"


def _clean_phone(raw: str) -> str:
    raw = unquote(raw).strip()
    keep = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    return keep if 9 <= sum(ch.isdigit() for ch in keep) <= 15 else ""


class ContactDetails(Actor):
    name = "contact-details"
    dataset_schema = {
        "fields": shape("startUrl emails phones socialProfiles pagesRead",
                        startUrl=STR, organization=STR_OR_NULL, legalName=STR_OR_NULL, vatId=STR_OR_NULL, address=STR_OR_NULL,
                        emails=many(shape("address foundOn role", address=STR, foundOn=STR_OR_NULL, role=BOOL)),
                        phones=many(shape("number foundOn", number=STR, foundOn=STR_OR_NULL)),
                        socialProfiles=OBJ, pagesRead=STRS, maskedPersonalEmails=INT, maskedTextPhones=INT),
        "views": {"overview": {"title": "Overview", "flatten": True,
                               "fields": ["startUrl", "organization", "vatId", "address", "socialProfiles.linkedin",
                                          "socialProfiles.facebook", "socialProfiles.instagram"]}},
    }
    title = "Contact Details"
    description = ("E-mails, phone numbers, social profiles and address an organisation publishes on "
                   "its own website. Role addresses kept, personal ones masked by default (GDPR).")
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPagesPerSite": {"type": "integer", "default": 8, "minimum": 1, "maximum": 100},
            "pagePatterns": {"type": "array", "items": {"type": "string"}, "default": DEFAULT_PATTERNS,
                             "description": "Besides the start page, read linked pages matching one of these globs"},
            "minIntervalSecs": MIN_INTERVAL,
            "render": RENDER,
            "waitForSelector": WAIT_FOR,
            "browserActions": BROWSER_ACTIONS,
            "redactPii": REDACT,
        },
    }

    def site(self, ctx, start: str) -> dict:
        strict = ctx.redact
        emails, masked, phones, text_phones, social, sources = {}, set(), {}, set(), {}, set()
        org = {"name": None, "address": None, "legalName": None, "vatId": None}

        def add_email(addr, where):
            addr = addr.strip().strip(".").lower()
            if not _EMAIL_RE.fullmatch(addr):
                return
            if strict and not is_role_address(addr):
                masked.add(addr)
                return
            emails.setdefault(addr, where)

        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            url = res.final_url or req["url"]
            sources.add(url)
            for href in doc.contact_links:
                scheme, _, rest = href.partition(":")
                target = unquote(rest.split("?", 1)[0])
                if scheme.lower() == "mailto":
                    for a in target.split(","):
                        add_email(a, url)
                elif scheme.lower() == "tel" and (p := _clean_phone(target)):
                    phones.setdefault(p, url)
            text = (doc.markdown or "") + "\n" + (doc.contact_text or "")
            for start, end in find_addresses(text):
                add_email(text[start:end], url)
            for start, end in find_phones(text):
                if p := _clean_phone(text[start:end]):
                    text_phones.add(p)
            for link in doc.links:
                sp = social_profile(link["url"])
                if sp:
                    social.setdefault(sp[0], sp[1])
            for obj in things(doc.jsonld, lambda names: any(map(is_organization_type, names))).own:
                org["name"] = org["name"] or _text(obj.get("name"))
                org["legalName"] = org["legalName"] or _text(obj.get("legalName"))
                org["vatId"] = org["vatId"] or _text(obj.get("vatID")) or _text(obj.get("taxID"))
                tel = obj.get("telephone")
                for t in (tel if isinstance(tel, list) else [tel]):
                    if p := _clean_phone(_text(t) or ""):
                        phones.setdefault(p, url)
                mail = obj.get("email")
                for e in (mail if isinstance(mail, list) else [mail]):
                    if isinstance(e, str):
                        add_email(e.removeprefix("mailto:"), url)
                addr = plain(obj.get("address"))
                org["address"] = org["address"] or (", ".join(filter(None, (_name(addr.get(k)) for k in (
                    "streetAddress", "postalCode", "addressLocality", "addressCountry")))) or None
                    if isinstance(addr, dict) else _text(addr))
                same = obj.get("sameAs")
                for s in (same if isinstance(same, list) else [same]):
                    if isinstance(s, str) and (sp := social_profile(s)):
                        social.setdefault(sp[0], sp[1])

        include = [start] + [g for g in ctx.input["pagePatterns"]]
        # a queue of its own per site: the run's durable queue counts the pages of every
        # site before this one, so from the third or fourth site on nothing was read
        ctx.crawler().crawl([start], on_page, max_pages=ctx.input["maxPagesPerSite"], max_depth=1,
                            include=include, queue=MemoryRequestQueue())
        only_text = sorted(text_phones - set(phones))
        rec = {
            "startUrl": start, "organization": org["name"], "legalName": org["legalName"], "vatId": org["vatId"],
            "address": org["address"],
            "emails": [{"address": a, "foundOn": w, "role": is_role_address(a)} for a, w in emails.items()],
            "phones": [{"number": p, "foundOn": w} for p, w in phones.items()],
            "socialProfiles": social, "pagesRead": sorted(sources),
        }
        if strict:
            rec["maskedPersonalEmails"] = len(masked)
            rec["maskedTextPhones"] = len(only_text)
        else:
            rec["emails"] += [{"address": a, "foundOn": None, "role": False} for a in sorted(masked)]
            rec["phones"] += [{"number": p, "foundOn": None} for p in only_text]
        return rec

    def run(self, ctx):
        strict = ctx.redact
        ctx.redact = False                 # this actor applies its own, field-aware policy above
        try:
            for start in ctx.pending(ctx.input["startUrls"]):
                ctx.redact = strict
                rec = self.site(ctx, start)
                ctx.redact = False
                if strict:                 # free-text fields still go through the normal redaction
                    for k in ("organization", "legalName", "address"):
                        rec[k] = redact_obj(rec[k], k)
                ctx.push_data(rec)
        finally:
            ctx.redact = strict
            found = [(rec["emails"], rec["phones"], rec["socialProfiles"]) for rec in ctx.dataset.iter_items()]
            ctx.set_value("OUTPUT", {"sites": len(found), "withEmail": sum(bool(e) for e, _, _ in found),
                                     "withPhone": sum(bool(p) for _, p, _ in found),
                                     "withSocial": sum(bool(s) for _, _, s in found)})
