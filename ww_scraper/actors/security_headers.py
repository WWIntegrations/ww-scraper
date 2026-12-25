"""security-headers: one request per origin, grade the HTTP security headers A-F with
reasons. Cookie values are never stored, only their names and flags.

A header that is sent twice arrives as one value with a comma, and counts as browsers read it: every
Content-Security-Policy holds, the first nosniff and Strict-Transport-Security count, and the last
Referrer-Policy that a browser knows."""
from __future__ import annotations

import re

from ..actor import MIN_INTERVAL, REDACT, START_URLS, Actor
from ..compliance import origin_of
from ..schema import BOOL, INT, STR, STR_OR_NULL, STRS, many, one_of, shape

HSTS_MIN = 15552000  # 180 days
GRADES = ((90, "A"), (80, "B"), (70, "C"), (60, "D"), (50, "E"), (0, "F"))
SAFE_REFERRER = {"no-referrer", "same-origin", "strict-origin",
                 "strict-origin-when-cross-origin", "origin", "origin-when-cross-origin"}
REFERRER = SAFE_REFERRER | {"unsafe-url", "no-referrer-when-downgrade"}
_ANYONE = {"*", "http:", "https:"}


def _policies(csp: str) -> list:
    """The directives of every policy, {name: values}."""
    out = []
    for policy in csp.split(","):
        found = {}
        for part in policy.split(";"):
            bits = part.split()
            if bits:
                found.setdefault(bits[0].lower(), [b.lower() for b in bits[1:]])
        if found:
            out.append(found)
    return out


def _scripts(csp: list) -> list:
    """What the policies that rule over scripts allow. A script runs when all of them let it."""
    return [p.get("script-src", p.get("default-src")) for p in csp if "script-src" in p or "default-src" in p]


def _inline(sources: list) -> bool:
    """'unsafe-inline' means nothing beside a nonce, a hash or 'strict-dynamic'."""
    return "'unsafe-inline'" in sources and not any(
        s.startswith(("'nonce-", "'sha256-", "'sha384-", "'sha512-", "'strict-dynamic'")) for s in sources)


def _split(value: str) -> list:
    return [v.strip() for v in value.split(",") if v.strip()]


def grade_headers(headers: dict, final_url: str, cookies=None) -> dict:
    """Pure function. headers: lower-cased names. Returns score, grade, reasons, checks."""
    h = {k.lower(): v for k, v in (headers or {}).items()}
    https = final_url.lower().startswith("https://")
    reasons, checks = [], {}
    score = 100

    def bad(points, msg):
        nonlocal score
        score -= points
        reasons.append(f"-{points}: {msg}")

    checks["https"] = https
    if not https:
        bad(30, "final URL is not HTTPS")

    hsts = h.get("strict-transport-security", "")
    checks["hsts"] = hsts or None
    if https:
        if not hsts:
            bad(15, "Strict-Transport-Security (HSTS) missing")
        else:
            m = re.search(r"max-age\s*=\s*\"?(\d+)", hsts, re.I)
            age = int(m.group(1)) if m else 0
            if age < HSTS_MIN:
                bad(5, f"HSTS max-age {age} < {HSTS_MIN} (180 days)")

    csp = h.get("content-security-policy", "")
    checks["csp"] = csp or None
    policies = _policies(csp)
    scripts = _scripts(policies)
    if not policies:
        bad(20, "Content-Security-Policy missing")
    elif not scripts:
        bad(5, "CSP has no script-src/default-src")
    else:
        if all(map(_inline, scripts)):
            bad(5, "CSP allows 'unsafe-inline' scripts")
        if all("'unsafe-eval'" in sources for sources in scripts):
            bad(5, "CSP allows 'unsafe-eval'")

    xfo = h.get("x-frame-options", "").strip().upper()
    checks["xFrameOptions"] = xfo or None
    frames = [p["frame-ancestors"] for p in policies if "frame-ancestors" in p]
    checks["frameAncestors"] = ", ".join(" ".join(sources) for sources in frames) or None
    if frames:                              # X-Frame-Options is not looked at then
        if all(_ANYONE.intersection(sources) for sources in frames):
            bad(10, "no clickjacking protection (CSP frame-ancestors lets every site in)")
    elif not xfo:
        bad(10, "no clickjacking protection (X-Frame-Options or CSP frame-ancestors)")
    elif not {"DENY", "SAMEORIGIN"}.intersection(_split(xfo)):
        bad(5, f"X-Frame-Options has invalid value {xfo!r}")

    xcto = h.get("x-content-type-options", "").strip().lower()
    checks["xContentTypeOptions"] = xcto or None
    if xcto.partition(",")[0].strip() != "nosniff":
        bad(10, "X-Content-Type-Options: nosniff missing")

    rp = h.get("referrer-policy", "").strip().lower()
    checks["referrerPolicy"] = rp or None
    known = [v for v in _split(rp) if v in REFERRER]
    if not rp:
        bad(5, "Referrer-Policy missing")
    elif not known:
        bad(5, f"Referrer-Policy has invalid value {rp!r}")
    elif known[-1] not in SAFE_REFERRER:
        bad(5, f"Referrer-Policy {known[-1]!r} leaks full URLs")

    pp = h.get("permissions-policy", "")
    checks["permissionsPolicy"] = pp or None
    if not pp:
        bad(5, "Permissions-Policy missing")

    coop = h.get("cross-origin-opener-policy", "")
    corp = h.get("cross-origin-resource-policy", "")
    checks["coop"], checks["corp"] = coop or None, corp or None
    if not coop:
        bad(3, "Cross-Origin-Opener-Policy missing")
    if not corp:
        bad(2, "Cross-Origin-Resource-Policy missing")

    cookies = cookies or []
    checks["cookies"] = cookies
    no_secure = [c["name"] for c in cookies if not c.get("secure")]
    no_http = [c["name"] for c in cookies if not c.get("httponly")]
    no_same = [c["name"] for c in cookies if not c.get("samesite")]
    if https and no_secure:
        bad(min(10, 5 * len(no_secure)), f"cookies without Secure: {', '.join(no_secure[:5])}")
    if no_http:
        bad(min(6, 3 * len(no_http)), f"cookies without HttpOnly: {', '.join(no_http[:5])}")
    if no_same:
        bad(min(4, 2 * len(no_same)), f"cookies without SameSite: {', '.join(no_same[:5])}")

    for name in ("server", "x-powered-by"):
        v = h.get(name, "")
        if re.search(r"\d", v):
            bad(2, f"{name} header discloses a version ({v[:40]})")

    score = max(0, score)
    grade = next(g for floor, g in GRADES if score >= floor)
    return {"score": score, "grade": grade, "reasons": reasons, "checks": checks}


class SecurityHeaders(Actor):
    name = "security-headers"
    title = "Security Headers Grader"
    description = "Grade HTTP security headers per origin (CSP, HSTS, XFO, cookies...) A-F."
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": START_URLS,
            "minIntervalSecs": MIN_INTERVAL,
            "redactPii": REDACT,
        },
    }

    dataset_schema = {"fields": shape(
        # a site that did not answer has only the error
        "origin url", origin=STR, url=STR, error=STR, finalUrl=STR, status=INT, httpsRedirect=BOOL, score=INT,
        grade=one_of(*(grade for _, grade in GRADES)), reasons=STRS,
        checks=shape("https cookies", https=BOOL, cookies=many(shape(
            "name secure httponly samesite", name=STR, secure=BOOL, httponly=BOOL, samesite=STR_OR_NULL)),
            **dict.fromkeys(("hsts", "csp", "xFrameOptions", "frameAncestors", "xContentTypeOptions", "referrerPolicy",
                             "permissionsPolicy", "coop", "corp"), STR_OR_NULL)))}

    def run(self, ctx):
        crawler = ctx.crawler()
        firsts = {}
        for u in ctx.input["startUrls"]:
            firsts.setdefault(origin_of(u), u)
        for origin in ctx.pending(firsts):
            url = firsts[origin]
            res = crawler.fetch(url, accept_types=None, read_body=False)
            if res.error and not res.status:
                ctx.record_failure(url, res.error)
                ctx.push_data({"origin": origin, "url": url, "error": res.error})
                continue
            out = grade_headers(res.headers, res.final_url, res.set_cookies)
            ctx.push_data({
                "origin": origin, "url": url, "finalUrl": res.final_url, "status": res.status,
                "httpsRedirect": url.startswith("http://") and res.final_url.startswith("https://"),
                **out,
            })
