"""product-catalog: products, prices and availability from any online shop that publishes
schema.org Product data (most do, because search engines show it as rich results).

No per-shop selectors to write or to break after a redesign: the actor reads the shop's own
machine-readable data (JSON-LD, including @graph nodes joined by @id, ProductGroup variants
and AggregateOffer price ranges; microdata when a page has no JSON-LD product; Open Graph
product tags as the last fallback), normalises it (prices in local formats such as
"1.299,00 zł", one schema.org name per availability, absolute image URLs), removes duplicates
by GTIN, SKU or URL within a shop, and flags records a merchant feed would reject (no price, no currency,
no availability, no image).
"""
from __future__ import annotations

import collections
import math
import re
import unicodedata
from typing import NamedTuple

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor)
from ..address import absolute, is_web
from ..extract import _unescape_left
from ..schema import INT_OR_NULL, NUM_OR_NULL, STR, STR_OR_NULL, STRS, shape
from ..schema_types import type_names
from ._api import first, html_to_text, only, plain
from ._schema_org import Once, Things, by_page, flatten_jsonld, place, site, things

GTIN_KEYS = ("gtin", "gtin13", "gtin12", "gtin14", "gtin8", "isbn")
PRODUCT_TYPES = {"Product", "ProductGroup", "IndividualProduct", "ProductModel", "SomeProducts", "DietarySupplement",
                 "Vehicle", "Car", "Motorcycle", "MotorizedBicycle", "BusOrCoach"}


def _name(v):
    """The name of a thing (a brand, a person, a country), given as an object or as text."""
    v = plain(v)
    return _text(v.get("name") if isinstance(v, dict) else v)


def _text(v):
    """A value as text; some sites write sizes, article numbers and tax numbers as JSON numbers."""
    v = plain(v)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return format(v, ".15g") if isinstance(v, float) else str(v)
    return (_unescape_left(v.strip()) or None) if isinstance(v, str) else None


def _int(v):
    v = only(v)
    try:
        return int(v) if v not in (None, "") and not isinstance(v, bool) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _category(v):
    """Category as text; some shops write it as HTML links to their category pages."""
    v = _name(v)
    return (html_to_text(v, limit=500) or None) if v and "<" in v else v


def _url(v, base):
    """First URL of a value (string, list, ImageObject), absolute against base; http(s) only."""
    v = plain(v)
    if isinstance(v, dict):
        v = plain(v.get("url") or v.get("contentUrl") or v.get("@id"))
    if not isinstance(v, str) or not v.strip():
        return None
    v = absolute(base, v)
    return v if is_web(v) else None


# Availability as shops write it (schema.org URLs, bare names, Open Graph and merchant-feed
# words) -> one schema.org ItemAvailability name. Keyed on lower-case letters only.
_AVAILABILITY = {
    "instock": "InStock", "outofstock": "OutOfStock", "soldout": "SoldOut", "preorder": "PreOrder",
    "presale": "PreSale", "backorder": "BackOrder", "availablefororder": "BackOrder",
    "limitedavailability": "LimitedAvailability", "onlineonly": "OnlineOnly",
    "instoreonly": "InStoreOnly", "discontinued": "Discontinued", "madetoorder": "MadeToOrder",
    "reserved": "Reserved",
}


def _enum(v):
    """https://schema.org/InStock, InStock, "in stock", in_stock -> InStock; unknown names kept"""
    v = _name(v)
    if not v:
        return None
    v = v.rstrip("/").rsplit("/", 1)[-1]
    return _AVAILABILITY.get(re.sub(r"[^a-z]", "", v.lower()), v)


_CURRENCY_EDGE = re.compile(r"^[^\d.,\-]{0,8}|[^\d.,]{0,8}$")    # "US$ ", " zł", " PLN", "€"
_GROUPING = re.compile(r"[\s  ']")                     # 1 299 / 1'299


_RAISED = "[\u2070\u00b9\u00b2\u00b3\u2074-\u2079\u2080-\u2089]"
# 19\u2079\u2079 zł, 1.299\u20ac\u2070\u2070
_CENTS = re.compile(rf"^(\D*\d{{1,3}}(?:[.,]\d{{3}})+|[^,.]*\d)([^\w,.]{{0,3}})({_RAISED}{{2}})(?!{_RAISED})")


def _num(v):
    """A price as a float. Strings may carry a currency sign or code and local separators:
    "1.299,00", "1 299,00 zł", "1,299.00", "$49.99", "19\u2079\u2079 zł". With both separators the last one is the
    decimal mark; a lone comma before exactly three digits groups thousands ("1,299");
    a lone dot is a decimal mark, as schema.org writes prices ("1.299" is 1.299)."""
    v = only(v)
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        try:
            return float(v) if math.isfinite(v) else None
        except OverflowError:                       # a number of several hundred digits
            return None
    if not isinstance(v, str) or len(v) > 64:
        return None
    v = _CENTS.sub(lambda m: f"{re.sub('[.,]', '', m[1])}.{unicodedata.normalize('NFKC', m[3])}{m[2]}", v.strip())
    if re.search(_RAISED + "{3}", v):               # cents and a note?
        return None
    s = _CURRENCY_EDGE.sub("", _GROUPING.sub("", re.sub(_RAISED, "", v)))
    if not re.fullmatch(r"-?[\d.,]*\d[\d.,]*", s):
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        sep = "." if dec == "," else ","
        if s.count(dec) != 1:
            return None
        whole, frac = s.split(dec)
        whole = _ungroup(whole, sep)
        s = None if whole is None else f"{whole}.{frac}"
    elif s.count(",") + s.count(".") > 1:
        s = _ungroup(s, "," if "," in s else ".")
    elif "," in s:
        whole, frac = s.split(",")
        s = whole + frac if len(frac) == 3 and whole.strip("-0") else f"{whole}.{frac}"
    if s is None:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _rating(v):
    """A rating: "4,667" is not four thousand."""
    v = only(v)
    return _num(v.replace(",", ".") if isinstance(v, str) and v.count(",") == 1 and "." not in v else v)


def _how_many(v):
    """A number of reviews: "1.234" is not one."""
    v = only(v)
    return _num(re.sub(r"\D", "", v) if isinstance(v, str) and re.fullmatch(r"\s*\d{1,3}(?:[.,\s]\d{3})+\s*", v) else v)


def _ungroup(s, sep):
    """'12.345.678' -> '12345678' when every group after the first has three digits."""
    if sep not in s:
        return s
    head, *groups = s.split(sep)
    if not head.lstrip("-") or not all(len(g) == 3 and g.isdigit() for g in groups):
        return None
    return head + "".join(groups)


# priceType values that name a reference price, not what the buyer pays (schema.org
# PriceTypeEnumeration; Google reads StrikethroughPrice as the crossed-out "was" price)
_REFERENCE_PRICE = {"strikethroughprice", "listprice", "srp", "msrp", "minimumadvertisedprice",
                    "invoiceprice"}


def _spec(offer: dict) -> dict:
    """The selling price specification of an Offer: priceSpecification may be one object or a
    list (WooCommerce writes a list), and a list may carry a crossed-out reference price."""
    spec = offer.get("priceSpecification")
    specs = [x for x in (spec if isinstance(spec, list) else [spec]) if isinstance(x, dict)]
    selling = [x for x in specs
               if re.sub(r"[^a-z]", "", (_enum(x.get("priceType")) or "").lower()) not in _REFERENCE_PRICE]
    return (selling or specs or [{}])[0]


class _Offer(NamedTuple):
    price: float | None = None
    low: float | None = None
    high: float | None = None
    currency: str | None = None
    availability: str | None = None
    condition: str | None = None
    valid_until: str | None = None
    sellers: int | None = None


def _one_offer(o: dict, inner: bool) -> _Offer:
    spec = _spec(o)
    price = _num(first(o.get("price"), spec.get("price")))
    low, high = _num(first(o.get("lowPrice"), spec.get("minPrice"))), _num(first(o.get("highPrice"), spec.get("maxPrice")))
    out = _Offer(price, low, high,
                 _text(only(first(o.get("priceCurrency"), spec.get("priceCurrency")))), _enum(o.get("availability")),
                 _enum(o.get("itemCondition")), _text(o.get("priceValidUntil")), 1)
    if "AggregateOffer" not in type_names(o):
        return out._replace(low=None, high=None) if price is not None else out
    out = out._replace(sellers=_int(o.get("offerCount")))
    if out.low is not None or out.high is not None:
        return out._replace(price=None)     # it goes from ... to ...
    if price is None and not inner:         # it only holds the offers
        of_them = _offer(o.get("offers"), inner=True)
        return _Offer(*(mine if mine is not None else theirs for mine, theirs in zip(out, of_them)))
    return out


def _offer(offers, inner=False) -> _Offer:
    """What an Offer says, an AggregateOffer, or a list of them: the lowest price, and from ... to ... when there are
    several. WooCommerce writes a list with one AggregateOffer in it."""
    items = [_one_offer(o, inner) for o in (offers if isinstance(offers, list) else [offers]) if isinstance(o, dict)]
    if len(items) < 2:
        return items[0] if items else _Offer()
    priced = [o for o in items if o.price is not None]
    best = min(priced, key=lambda o: o.price) if priced else items[0]
    prices = [x for o in items for x in (o.price, o.low, o.high) if x is not None]
    low, high = (min(prices), max(prices)) if len(prices) > 1 else (best.low, best.high)
    many = [o.sellers for o in items]
    return best._replace(low=low, high=high, sellers=None if None in many else sum(many))


def product(obj: dict, page_url: str, parent: dict | None = None) -> dict:
    """parent: the group a variant belongs to, with its description as text. It says what the variant leaves out, but
    for the GTIN: that is the number of one article."""
    base = dict({k: v for k, v in (parent or {}).items() if k not in GTIN_KEYS}, **obj)
    price, lo, hi, cur, avail, cond, valid, offers = _offer(obj.get("offers") or (parent or {}).get("offers"))
    rating = plain(base.get("aggregateRating"))
    rating = rating if isinstance(rating, dict) else {}
    rec = {
        "name": _name(base.get("name")), "url": _url(obj.get("url"), page_url) or page_url, "pageUrl": page_url,
        "sku": _text(base.get("sku")), "gtin": next(filter(None, (_text(base.get(k)) for k in GTIN_KEYS)), None),
        "mpn": _text(base.get("mpn")),
        "brand": _name(base.get("brand")), "category": _category(base.get("category")),
        "price": price, "lowPrice": lo, "highPrice": hi, "currency": cur, "availability": avail,
        "condition": cond, "priceValidUntil": valid, "offerCount": offers,
        "image": _url(base.get("image"), page_url),
        "rating": _rating(rating.get("ratingValue")),
        "reviewCount": _how_many(first(rating.get("reviewCount"), rating.get("ratingCount"))),
        "color": _text(base.get("color")),
        "size": _name(base.get("size")),
        "description": html_to_text(plain(obj.get("description")), limit=1000) or (parent or {}).get("description"),
        "variantOf": _name(parent.get("name")) if parent else None,
    }
    issues = []
    if rec["price"] is None and rec["lowPrice"] is None:
        issues.append("no price")
    if (rec["price"] is not None or rec["lowPrice"] is not None) and not rec["currency"]:
        issues.append("price without currency")
    if not rec["availability"]:
        issues.append("no availability")
    if not rec["image"]:
        issues.append("no image")
    if not (rec["gtin"] or rec["mpn"]) and rec["brand"]:
        issues.append("brand without GTIN or MPN")
    rec["issues"] = issues
    return rec


def _joined(objects: list, page_url: str):
    """-> resolve(obj): obj with every {"@id": ...} reference among its own values replaced by
    the node of that @id elsewhere on the page (@graph markup keeps Offer and Brand apart).
    One level only, so a reference cycle cannot recurse."""
    index = {}
    for o in objects:
        i = o.get("@id")
        for key in (i, absolute(page_url, i)) if isinstance(i, str) else ():
            if key:
                index.setdefault(key, o)

    def ref(v):
        if isinstance(v, dict) and isinstance(v.get("@id"), str) and not set(v) - {"@id", "@type"}:
            return index.get(v["@id"]) or index.get(absolute(page_url, v["@id"])) or v
        return v

    def resolve(obj):
        return {k: ([ref(x) for x in v] if isinstance(v, list) else ref(v)) for k, v in obj.items()}
    return resolve


def _one_or_more(obj: dict, page_url: str, resolve) -> list:
    """[([key], record)]: of the product, or of every variant of a group."""
    obj = resolve(obj)
    variants = obj.get("hasVariant")
    variants = [resolve(v) for v in (variants if isinstance(variants, list) else [variants]) if isinstance(v, dict)]
    if not variants:
        rec = product(obj, page_url)
        return [([dedupe_key(rec)], rec)]
    parent = {k: v for k, v in obj.items() if k not in ("hasVariant", "@type", "@id")}
    parent["description"] = html_to_text(plain(obj.get("description")), limit=1000) or None
    out = [([dedupe_key(rec)], rec) for rec in (product(v, page_url, parent) for v in variants)]
    named = all(any(v.get(k) for k in ("sku", *GTIN_KEYS)) for v in variants)
    if not named or len({key for (key,), _ in out}) < len(out):
        # nothing tells them apart but their place in the group
        group = _text(obj.get("productGroupID")) or _text(obj.get("sku")) or place(_url(obj.get("url"), page_url) or page_url)
        out = [([f"{site(page_url)} group:{group}:{i}"], rec) for i, (_, rec) in enumerate(out)]
    return out


def _records(blocks, page_url: str) -> Things:
    resolve = _joined(flatten_jsonld(blocks), page_url)
    return by_page(things(blocks, lambda names: not PRODUCT_TYPES.isdisjoint(names)),
                   lambda obj: _one_or_more(obj, page_url, resolve), page_url)


def products_in(doc, page_url: str) -> Things:
    """The products of a page, as by_page() gives them. Microdata counts where JSON-LD names no product, or only others
    than the one of the page."""
    found = _records(doc.jsonld, page_url)
    if not found.own:
        more = _records(doc.microdata, page_url)
        if not found.listed or len(more.own) == 1:
            found = Things(more.own, found.listed or more.listed, found.left + more.left)
    if not found.own and doc.og.get("og:type", "").startswith("product"):
        og = doc.og
        rec = product({
            "name": og.get("og:title"), "image": og.get("og:image"),
            "sku": og.get("product:retailer_item_id"), "brand": og.get("product:brand"),
            "offers": {"price": first(og.get("product:price:amount"), og.get("og:price:amount")),
                       "priceCurrency": first(og.get("product:price:currency"), og.get("og:price:currency")),
                       "availability": og.get("product:availability")}}, page_url)
        found.own.append(([dedupe_key(rec)], rec))
    return found


def products_on_page(doc, page_url: str) -> list:
    found = products_in(doc, page_url)
    return [rec for _, rec in found.own + found.listed]


def dedupe_key(p: dict) -> str:
    """The shop with the GTIN, else with the SKU, colour and size, else the product's own URL. A product without
    any of them (a listing page in microdata) is told apart by its name on that page."""
    if p["gtin"]:
        return f"{site(p['pageUrl'])} gtin:{p['gtin']}"
    if p["sku"]:
        return f"{site(p['pageUrl'])} sku:{p['sku']}:{p['color']}:{p['size']}"
    if p["url"] != p["pageUrl"]:
        return place(p["url"])
    return f"{p['pageUrl']}#name:{p['name']}"


class ProductCatalog(Actor):
    name = "product-catalog"
    dataset_schema = {
        "fields": shape("name url pageUrl price currency availability issues",
                      name=STR_OR_NULL, url=STR_OR_NULL, pageUrl=STR, sku=STR_OR_NULL, gtin=STR_OR_NULL, mpn=STR_OR_NULL,
                      brand=STR_OR_NULL, category=STR_OR_NULL, price=NUM_OR_NULL, lowPrice=NUM_OR_NULL,
                      highPrice=NUM_OR_NULL, currency=STR_OR_NULL, availability=STR_OR_NULL, condition=STR_OR_NULL,
                      priceValidUntil=STR_OR_NULL, offerCount=INT_OR_NULL, image=STR_OR_NULL, rating=NUM_OR_NULL,
                      reviewCount=NUM_OR_NULL, color=STR_OR_NULL, size=STR_OR_NULL, description=STR_OR_NULL,
                      variantOf=STR_OR_NULL, issues=STRS),
        "views": {"overview": {"title": "Overview", "fields": ["name", "sku", "gtin", "brand", "price", "currency",
                                                                "availability", "url"]}},
    }
    title = "Product Catalog"
    description = ("Products, prices and availability from any shop that publishes schema.org data: "
                   "no per-shop selectors, duplicates removed, feed problems flagged.")
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "maxPages": {"type": "integer", "default": 200, "minimum": 1, "maximum": 50000},
            "maxDepth": {"type": "integer", "default": 3, "minimum": 0, "maximum": 20},
            "includeGlobs": {"type": "array", "items": {"type": "string"}, "default": [],
                             "description": "Follow only links matching one of these globs (e.g. */produkt/*)"},
            "excludeGlobs": {"type": "array", "items": {"type": "string"},
                             "default": ["*/cart*", "*/koszyk*", "*/checkout*", "*/login*", "*/konto*",
                                         "*/account*", "*?*sort=*", "*?*filter*"]},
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

    def run(self, ctx):
        inp = ctx.input
        count = ctx.counts(pages=0, pagesWithProducts=0, products=0, onlyInLists=0, duplicates=0, leftOut=0, withIssues=0,
                           currencies={}, availability={})

        def store(items) -> int:
            stored = ctx.push_data(items)
            count.add(products=stored, withIssues=sum(bool(p["issues"]) for p in items),
                      currencies=collections.Counter(p["currency"] for p in items if p["currency"]),
                      availability=collections.Counter(p["availability"] for p in items if p["availability"]))
            return stored

        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            page = res.final_url or req["url"]
            found = products_in(doc, page)
            count.add(pages=1, pagesWithProducts=bool(found.own or found.listed))
            once.page(found, (page, req["url"]))

        with Once(ctx, count, store) as once:
            ctx.crawler().crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"],
                                include=inp["includeGlobs"] or None, exclude=inp["excludeGlobs"] or None)
