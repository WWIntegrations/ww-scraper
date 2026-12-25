"""package-info: metadata of open-source packages from the registries' own JSON APIs:
npm (registry.npmjs.org), RubyGems (rubygems.org/api/v1) and Packagist (packagist.org).
Latest version, its release date, licence, description, homepage, repository, runtime
dependencies, downloads where the registry publishes them, and deprecation.

PyPI is not included on purpose: pypi.org's robots.txt disallows /pypi/*/json, and
ww-scraper never works around robots.txt. Personal fields (maintainer names and e-mail
addresses) are not read.
"""
from __future__ import annotations

import collections
import re
from urllib.parse import quote

from ..actor import REDACT, Actor
from ..schema import INT, INT_OR_NULL, OBJ_OR_NULL, STR, STR_OR_NULL, STRS, one_of, shape
from ._api import dig, first, get_json

SPEC = re.compile(r"(npm|rubygems|packagist):(\S+)")
NPM_NAME = re.compile(r"(@[a-z0-9][a-z0-9._~-]*/)?[A-Za-z0-9][A-Za-z0-9._~-]{0,213}")     # capitals: names from before 2017
GEM_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
PACKAGIST_NAME = re.compile(r"[a-z0-9]+(?:[_.-][a-z0-9]+)*/[a-z0-9]+(?:(?:[_.]|-{1,2})[a-z0-9]+)*")
UNSTABLE = re.compile(r"(^dev-|-dev$|alpha|beta|rc|\.x-dev)", re.I)


def _repo(v):
    if isinstance(v, dict):
        v = v.get("url")
    if not isinstance(v, str) or not v:
        return None
    v = re.sub(r"^git\+", "", v)
    v = re.sub(r"^git://", "https://", v)
    return re.sub(r"\.git$", "", v)


def _license(v):
    if isinstance(v, list):
        names = [x.get("type") if isinstance(x, dict) else x for x in v]
        names = [n for n in names if isinstance(n, str) and n]
        return " OR ".join(names) or None
    if isinstance(v, dict):
        v = v.get("type")
    return _word(v)


def _word(v):
    return v if isinstance(v, str) and v else None


def _number(release: dict) -> list:
    """The version of a release, to compare it with others: 7.4.10 is above 7.4.9."""
    return [int(n) for n in re.findall(r"\d+", _word(release.get("version_normalized")) or _word(release.get("version")) or "")
            if len(n) < 20]


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _record(ecosystem, name, **kw):
    rec = {"ecosystem": ecosystem, "name": name, "version": None, "publishedAt": None, "description": None,
           "license": None, "homepage": None, "repository": None, "dependencies": [], "downloads": None,
           "deprecated": None, "registryUrl": None}
    rec.update(kw)
    rec["dependencyCount"] = len(rec["dependencies"])
    issues = []
    if not rec["license"]:
        issues.append("no licence")
    if not rec["repository"]:
        issues.append("no source repository")
    if rec["deprecated"]:
        issues.append("deprecated")
    rec["issues"] = issues
    return rec


def npm(doc, name, url, published=None):
    deps = doc.get("dependencies") if isinstance(doc.get("dependencies"), dict) else {}
    return _record("npm", _word(doc.get("name")) or name, version=_word(doc.get("version")), publishedAt=published,
                   description=_word(doc.get("description")),
                   license=_license(doc.get("license") or doc.get("licenses")),
                   homepage=_word(doc.get("homepage")),
                   repository=_repo(doc.get("repository")),
                   dependencies=[f"{k} {v}" for k, v in sorted(deps.items())],
                   deprecated="deprecated" if doc.get("deprecated") is True else _word(doc.get("deprecated")), registryUrl=url,
                   engines=doc.get("engines") if isinstance(doc.get("engines"), dict) else None)


def rubygems(doc, name, url):
    deps = dig(doc, "dependencies", "runtime")
    deps = deps if isinstance(deps, list) else []
    return _record("rubygems", _word(doc.get("name")) or name, version=_word(doc.get("version")),
                   publishedAt=_word(doc.get("version_created_at")),
                   description=_word(doc.get("info")),
                   license=_license(doc.get("licenses")),
                   homepage=first(_word(doc.get("homepage_uri")), _word(doc.get("project_uri"))),
                   repository=_repo(doc.get("source_code_uri")),
                   dependencies=[f"{d.get('name')} {d.get('requirements')}".strip() for d in deps
                                 if isinstance(d, dict) and d.get("name")],
                   downloads=_count(doc.get("downloads")),
                   registryUrl=url)


def packagist(doc, name, url):
    pkg = doc.get("package") if isinstance(doc.get("package"), dict) else {}
    versions = pkg.get("versions") if isinstance(pkg.get("versions"), dict) else {}
    stable = [v for k, v in versions.items() if isinstance(v, dict) and not UNSTABLE.search(k)]
    # not the last one published: old versions still get security releases
    latest = max(stable, key=lambda v: (_number(v), _word(v.get("time")) or ""), default={})
    req = latest.get("require") if isinstance(latest.get("require"), dict) else {}
    abandoned = pkg.get("abandoned")
    return _record("packagist", _word(pkg.get("name")) or name, version=_word(latest.get("version")),
                   publishedAt=_word(latest.get("time")),
                   description=_word(pkg.get("description")),
                   license=_license(latest.get("license")),
                   homepage=_word(latest.get("homepage")),
                   repository=_repo(pkg.get("repository")),
                   dependencies=[f"{k} {v}" for k, v in sorted(req.items())],
                   downloads=_count(dig(pkg, "downloads", "total")),
                   deprecated=(f"abandoned, use {abandoned}" if isinstance(abandoned, str)
                               else "abandoned" if abandoned is True else None),
                   registryUrl=url)


class PackageInfo(Actor):
    name = "package-info"
    title = "Package Info"
    description = ("Latest version, licence, repository, dependencies and downloads of npm, RubyGems and "
                   "Packagist packages, from the registries' own JSON APIs.")
    NPM = "https://registry.npmjs.org/{}/latest"
    # what the registry says about a version has no date, and the whole package can be 30 MB: its search tells it
    NPM_DATE = "https://registry.npmjs.org/-/v1/search?size=5&text={}"
    RUBYGEMS = "https://rubygems.org/api/v1/gems/{}.json"
    PACKAGIST = "https://packagist.org/packages/{}.json"
    input_schema = {
        "type": "object",
        "required": ["packages"],
        "properties": {
            "packages": {"type": "array", "minItems": 1, "maxItems": 500,
                         "items": {"type": "string", "pattern": r"^(npm|rubygems|packagist):\S+$"},
                         "description": "npm:<name> (or npm:@scope/name), rubygems:<gem>, packagist:<vendor>/<name>",
                         "prefill": ["npm:react", "rubygems:rails", "packagist:symfony/console"],
                         "errorMessage": {"pattern": "use npm:<name>, rubygems:<gem> or packagist:<vendor>/<name>"}},
            "redactPii": REDACT,
        },
    }
    dataset_schema = {
        "fields": shape("ecosystem name version issues",
                        ecosystem=one_of("npm", "rubygems", "packagist"), name=STR, version=STR_OR_NULL,
                        publishedAt=STR_OR_NULL, description=STR_OR_NULL, license=STR_OR_NULL, homepage=STR_OR_NULL,
                        repository=STR_OR_NULL, dependencies=STRS, dependencyCount=INT, downloads=INT_OR_NULL,
                        deprecated=STR_OR_NULL, registryUrl=STR_OR_NULL, engines=OBJ_OR_NULL, issues=STRS),
        "views": {"overview": {"title": "Overview", "fields": ["ecosystem", "name", "version", "publishedAt",
                                                                "license", "dependencyCount", "repository"]}},
    }

    def _npm_date(self, crawler, doc):
        data, _ = get_json(crawler, self.NPM_DATE.format(quote(str(doc.get("name")), safe="@")))
        for found in (data.get("objects") if isinstance(data, dict) and isinstance(data.get("objects"), list) else ()):
            package = dig(found, "package")
            if isinstance(package, dict) and all(package.get(k) == doc.get(k) for k in ("name", "version")):
                return _word(package.get("date"))
        return None

    def _url(self, ecosystem, name):
        if ecosystem == "npm" and NPM_NAME.fullmatch(name):
            return self.NPM.format(quote(name, safe="@"))          # @scope%2Fname, as the registry expects
        if ecosystem == "rubygems" and GEM_NAME.fullmatch(name) and ".." not in name:
            return self.RUBYGEMS.format(name)
        if ecosystem == "packagist" and PACKAGIST_NAME.fullmatch(name):
            return self.PACKAGIST.format(name)
        return None

    def _look_up(self, ctx, crawler, spec):
        m = SPEC.fullmatch(spec)
        url = self._url(m.group(1), m.group(2)) if m else None
        if url is None:
            ctx.record_failure(spec, "not a valid package name for this registry")
            return None
        data, err = get_json(crawler, url)
        if err or not isinstance(data, dict):
            ctx.record_failure(url, err or "unexpected response")
            return None
        if m.group(1) == "npm":
            return npm(data, m.group(2), url, self._npm_date(crawler, data))
        return {"rubygems": rubygems, "packagist": packagist}[m.group(1)](data, m.group(2), url)

    def run(self, ctx):
        crawler = ctx.crawler()
        specs = list(dict.fromkeys(ctx.input["packages"]))
        try:
            for spec in ctx.pending(specs):
                ctx.set_status_message(f"{len(ctx.queue.done) + 1}/{len(specs)} packages read")
                rec = self._look_up(ctx, crawler, spec)
                if rec is not None:
                    if rec["description"]:
                        rec["description"] = ctx.redact_text(rec["description"])
                    ctx.push_data(rec)
            ctx.set_status_message(f"{len(specs)}/{len(specs)} packages read")
        finally:
            found = collections.Counter(rec["ecosystem"] for rec in ctx.dataset.iter_items())
            failed = ctx.total_stats().get("failed", 0)
            ctx.set_value("OUTPUT", {"requested": sum(found.values()) + failed, "found": sum(found.values()),
                                     "failed": failed, "ecosystems": dict(found)})
