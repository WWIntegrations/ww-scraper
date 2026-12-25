"""Actor, input-schema validation, RunContext and the run lifecycle.

A run moves READY -> RUNNING -> SUCCEEDED | FAILED | ABORTED | TIMED-OUT, passing through
ABORTING or TIMING-OUT while an actor winds down after a stop was asked. Its record lives in
storage/runs/<id>.json; the run's default dataset, key-value store and request queue
share the run id. The validated input is stored under the key INPUT.
"""
from __future__ import annotations

import collections
import contextlib
import copy
import datetime
import difflib
import hashlib
import itertools
import json
import math
import os
import re
import sys
import threading
import time
import traceback

from . import jsontext, liveness
from .address import brief, no_start
from .archive import VOLATILE
from .compliance import MAX_WORKERS, MIN_INTERVAL_FLOOR, PoliteSession, host_list, redact_obj, redact_pii
from .stopping import stoppable
from .storage import Dataset, KeyValueStore, RequestQueue, Storage, check_name, new_id, valid_id

STATUSES = ("READY", "RUNNING", "ABORTING", "TIMING-OUT", "SUCCEEDED", "FAILED", "ABORTED",
            "TIMED-OUT")
TERMINAL = ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT")

# --- input schema ----------------------------------------------------------------------

_MSG = {
    "en": {
        "not_object": "input must be a JSON object",
        "unknown": "{f}: unknown field",
        "did_you_mean": " (did you mean {v}?)",
        "required": "{f}: field is required",
        "type": "{f}: expected {t}",
        "min": "{f}: must be >= {v}",
        "max": "{f}: must be <= {v}",
        "min_items": "{f}: needs at least {v} item(s)",
        "max_items": "{f}: at most {v} item(s) allowed",
        "min_len": "{f}: must be at least {v} character(s)",
        "max_len": "{f}: must be at most {v} character(s)",
        "enum": "{f}: must be one of {v}",
        "item_type": "{f}[{i}]: expected {t}",
        "pattern": "{f}: does not match the pattern {v}",
        "date": "{f}: expected a date as YYYY-MM-DD",
        "no_address": "{f}: no web address in it (expected https://...)",
    },
    "pl": {
        "not_object": "wejście musi być obiektem JSON",
        "unknown": "{f}: nieznane pole",
        "did_you_mean": " (czy chodziło o {v}?)",
        "required": "{f}: pole jest wymagane",
        "type": "{f}: oczekiwano typu {t}",
        "min": "{f}: wartość musi być >= {v}",
        "max": "{f}: wartość musi być <= {v}",
        "min_items": "{f}: potrzeba co najmniej {v} element(ów)",
        "max_items": "{f}: dozwolone najwyżej {v} element(ów)",
        "min_len": "{f}: co najmniej {v} znak(ów)",
        "max_len": "{f}: najwyżej {v} znak(ów)",
        "enum": "{f}: dozwolone wartości: {v}",
        "item_type": "{f}[{i}]: oczekiwano typu {t}",
        "pattern": "{f}: wartość nie pasuje do wzorca {v}",
        "date": "{f}: oczekiwano daty w formacie RRRR-MM-DD",
        "no_address": "{f}: brak adresu strony (oczekiwano https://...)",
    },
}

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    # NaN and infinity are not numbers here: nan < 0 is False, so they pass every bound
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def _no_constant(name):
    raise ValueError(f"{name} is not valid JSON here")


def _finite_float(text):
    v = float(text)
    if not math.isfinite(v):          # 1e999 parses to inf
        raise ValueError(f"{text} is out of range")
    return v


def loads_strict(raw):
    """json.loads that refuses NaN, Infinity and numbers too large for a float. Python's
    parser takes them by default, and a NaN slips through every minimum/maximum check."""
    return jsontext.mended(json.loads(raw, parse_constant=_no_constant, parse_float=_finite_float))


class InputError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def closest_names(word, names, n: int = 1, parts: bool = False) -> list:
    """Names the user probably meant by `word`: close spellings (case, "-" and "_" ignored)
    and, with parts=True, names that start with it or have it as a "-"-separated part."""
    if not isinstance(word, str) or not word or len(word) > 200:
        return []
    names = [x for x in names if isinstance(x, str)]
    norm = lambda s: s.lower().replace("_", "").replace("-", "")
    key = {norm(x): x for x in names}
    hits = [key[k] for k in difflib.get_close_matches(norm(word), list(key), n=n, cutoff=0.7)]
    if not hits and parts:
        w = word.lower()
        hits = [x for x in names if x.lower().startswith(w) or w in x.lower().split("-")][:n]
    return hits


def default_lang() -> str:
    lang = os.environ.get("WW_SCRAPER_LANG", "en").lower()[:2]
    return lang if lang in _MSG else "en"


def _pattern_ok(pattern, value) -> bool:
    try:
        return re.search(pattern, value) is not None
    except re.error:
        return False


def _field_errors(key, spec, v, m):
    """[(keyword, message)] for one present value; v is already type-checked."""
    out = []
    t = spec.get("type")
    if "enum" in spec and v not in spec["enum"]:
        out.append(("enum", m["enum"].format(f=key, v=", ".join(map(str, spec["enum"])))))
    if t in ("integer", "number"):
        if "minimum" in spec and v < spec["minimum"]:
            out.append(("minimum", m["min"].format(f=key, v=spec["minimum"])))
        if "maximum" in spec and v > spec["maximum"]:
            out.append(("maximum", m["max"].format(f=key, v=spec["maximum"])))
    if t == "string":
        if "minLength" in spec and len(v) < spec["minLength"]:
            out.append(("minLength", m["min_len"].format(f=key, v=spec["minLength"])))
        if "maxLength" in spec and len(v) > spec["maxLength"]:
            out.append(("maxLength", m["max_len"].format(f=key, v=spec["maxLength"])))
        if spec.get("pattern") and v and not _pattern_ok(spec["pattern"], v):
            out.append(("pattern", m["pattern"].format(f=key, v=spec["pattern"])))
        if spec.get("editor") == "datepicker" and v and not _DATE_RE.fullmatch(v):
            out.append(("format", m["date"].format(f=key)))
    if t == "array":
        if "minItems" in spec and len(v) < spec["minItems"]:
            out.append(("minItems", m["min_items"].format(f=key, v=spec["minItems"])))
        if "maxItems" in spec and len(v) > spec["maxItems"]:
            out.append(("maxItems", m["max_items"].format(f=key, v=spec["maxItems"])))
        items = spec.get("items") or {}
        it = items.get("type")
        for i, el in enumerate(v):
            if it and not _TYPES[it](el):
                out.append(("items", m["item_type"].format(f=key, i=i, t=it)))
            elif it == "string" and items.get("pattern") and not _pattern_ok(items["pattern"], el):
                out.append(("pattern", m["pattern"].format(f=f"{key}[{i}]", v=items["pattern"])))
    return out


def _custom(key, spec, keyword, message):
    """errorMessage: one text for the field, or {keyword: text}."""
    custom = spec.get("errorMessage")
    if isinstance(custom, str):
        return f"{key}: {custom}"
    if isinstance(custom, dict) and isinstance(custom.get(keyword), str):
        return f"{key}: {custom[keyword]}"
    return message


def validate_input(schema: dict, data, lang: str = None):
    """Validate data against a small JSON-Schema subset (type, required, default, enum,
    minimum/maximum, minLength/maxLength, pattern, minItems/maxItems, items.type and
    items.pattern, a YYYY-MM-DD check for editor "datepicker", and errorMessage).
    prefill, editor, sectionCaption and secret are hints for forms; see secret_fields().
    An array of strings also takes {"url": "..."} objects, the shape other scraping
    platforms use for start URLs; they are reduced to the URL string. startUrls without any web
    address is an error; one broken address among others is not, the run lists it as failed.
    Returns (clean_input, errors); errors are in English or Polish (lang='pl')."""
    m = _MSG.get((lang or default_lang())[:2], _MSG["en"])
    errors: list = []
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return {}, [m["not_object"]]
    props = schema.get("properties", {})
    clean = {}
    for key in data:
        if key not in props:
            near = closest_names(key, props)
            errors.append(m["unknown"].format(f=key) + (m["did_you_mean"].format(v=near[0]) if near else ""))
    for key, spec in props.items():
        if key not in data or data[key] is None:
            if key in schema.get("required", []):
                errors.append(_custom(key, spec, "required", m["required"].format(f=key)))
            elif "default" in spec:
                d = spec["default"]
                clean[key] = list(d) if isinstance(d, list) else d
            continue
        v = data[key]
        t = spec.get("type")
        if (t == "array" and isinstance(v, list)
                and (spec.get("items") or {}).get("type") == "string"):
            v = [el["url"] if isinstance(el, dict) and isinstance(el.get("url"), str) else el
                 for el in v]
        if t == "number" and isinstance(v, int) and not isinstance(v, bool):
            v = float(v)
        if t and not _TYPES[t](v):
            errors.append(_custom(key, spec, "type", m["type"].format(f=key, t=t)))
            continue
        wrong = [_custom(key, spec, kw, msg) for kw, msg in _field_errors(key, spec, v, m)]
        if key == "startUrls" and t == "array" and v and not wrong and all(map(no_start, v)):
            wrong.append(m["no_address"].format(f=key))
        errors += wrong
        clean[key] = v
    return clean, errors


def fill_secrets(actor, data):
    """A copy of data with missing secret fields taken from their environment variables."""
    if not isinstance(data, dict):
        return data
    data = dict(data)
    for key, env in secret_fields(actor.input_schema).items():
        if data.get(key) in (None, "") and env and os.environ.get(env):
            data[key] = os.environ[env]
    return data


def secret_fields(schema: dict) -> dict:
    """{field: env var name or None} for fields marked "secret": true. A secret is never
    written to the stored INPUT, a task, a log line or the console; when it is not given,
    it is read from the environment variable named by the field's "env"."""
    return {k: (spec.get("env") or None) for k, spec in (schema.get("properties") or {}).items()
            if spec.get("secret")}


# Common schema fragments reused by the actors.
START_URLS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 100,
              "title": "Start URLs", "description": "http(s) URLs to start from"}
MIN_INTERVAL = {"type": "number", "default": 1.0, "minimum": 0,
                "description": "Minimum seconds between requests to one host "
                               f"(never below {MIN_INTERVAL_FLOOR} outside the test switch)"}
CONCURRENCY = {"type": "integer", "default": 1, "minimum": 1, "maximum": MAX_WORKERS,
               "description": "Pages fetched at once; requests to one host stay spaced "
                              "by minIntervalSecs"}
EVERY_ADDRESS = {"type": "boolean", "default": False, "description": (
    "Read also the addresses that only lead to another copy of a page (?view=print, another sorting). Otherwise the crawl "
    "learns from the canonical addresses of a site which those are, leaves them out, and says so in the log")}
RENDER = {"enum": [False, True, "auto"], "default": False,
          "description": ("Run each page's scripts in a local headless Chrome before reading it: "
                          "true for every page, \"auto\" only for pages that look built by scripts")}
SCREENSHOT = {"type": "string", "enum": ["", "viewport", "fullPage"], "default": "",
              "description": "Save a screenshot of each rendered page in the run's key-value store"}
SCREENSHOT_FORMAT = {"type": "string", "enum": ["png", "jpeg"], "default": "png"}
PDF = {"type": "boolean", "default": False, "description": "Save each rendered page as a PDF in the key-value store"}
# browser interaction for rendered pages (any of them turns rendering on)
WAIT_FOR = {"type": "string", "default": "", "maxLength": 300,
            "description": "Rendered pages: wait until this CSS selector exists before reading the page"}
BROWSER_ACTIONS = {"type": "array", "items": {"type": "object"}, "default": [], "maxItems": 20, "editor": "json",
                   "description": ('Rendered pages: steps run before reading, e.g. [{"click": "#more"}, '
                                   '{"waitForSelector": ".item"}, {"scroll": "bottom"}, {"wait": 500}]')}
ACCEPT_LANGUAGE = {"type": "string", "default": "", "maxLength": 200,
                   "pattern": "^[A-Za-z0-9,;=.* -]*$",
                   "description": "Accept-Language sent with every request and to the browser, "
                                  "e.g. 'en-US,en;q=0.9' to get one language version of the site "
                                  "regardless of where the run happens"}
AUTOSCALE = {"type": "boolean", "default": False,
             "description": ("Let concurrency follow this machine's load and memory, between 1 and "
                             "maxConcurrency (per-host spacing is unchanged)")}
REDACT = {"type": "boolean", "default": True,
          "description": "Mask e-mail addresses and phone numbers in output (GDPR default)"}


DEFAULT_OUTPUT = {
    "items": {"title": "Items", "template": "/v2/datasets/{defaultDatasetId}/items"},
    "summary": {"title": "Summary (OUTPUT)",
                "template": "/v2/key-value-stores/{defaultKeyValueStoreId}/records/OUTPUT"},
}


class Actor:
    """Subclass, set name/title/description/input_schema and implement run(ctx).
    Optional: version, output_schema, dataset_schema, kv_schema (see ww_scraper/schema.py)."""

    name = ""
    title = ""
    description = ""
    version = ""                 # empty: the package version
    input_schema: dict = {"type": "object", "properties": {}}
    output_schema: dict = DEFAULT_OUTPUT
    dataset_schema: dict = None
    kv_schema: dict = None
    # False: content does not come through the crawler, so a purpose cannot be enforced and
    # a run that sets one is refused
    usage_gate = True
    # False: what a page marked noindex says is kept from the actor, whatever it stores: on_page() gets no doc, and
    # res.excluded is True. True for one that stores no content, or that says of every page whether it is marked
    reads_noindex = False
    # False: the result depends on more than the pages read (a screenshot, the answers of another program)
    replayable = True

    def replay_input(self, kv, data: dict) -> dict:
        """The input for a replay; kv is the original run's key-value store."""
        return data

    def memory(self, data: dict) -> list:
        """[(named store, key)] of what earlier runs left for this one, such as the postings a watch knows. An archive
        keeps a copy of it, and a replay starts from that copy."""
        return []

    def run(self, ctx: "RunContext") -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def get_version(self) -> str:
        from ._version import __version__
        return self.version or __version__

    def describe(self) -> dict:
        d = {"id": self.name, "name": self.name, "title": self.title, "version": self.get_version(),
             "description": self.description, "inputSchema": self.input_schema,
             "outputSchema": self.output_schema}
        if self.dataset_schema:
            d["datasetSchema"] = self.dataset_schema
        if self.kv_schema:
            d["keyValueStoreSchema"] = self.kv_schema
        return d


# --- run context -----------------------------------------------------------------------

class RunAborted(BaseException):
    """The run was asked to stop, or its time is up. Not an Exception, so that code which goes on
    after an error (one page, one source) does not go on after this."""


# query parameters whose values are credentials; their values are masked in any URL that
# is stored or logged, whether or not the value is a declared secret input
_CREDENTIAL_PARAMS = re.compile(
    r"(?i)^(?:api[_-]?key|apikey|key|token|access[_-]?token|refresh[_-]?token|id[_-]?token|auth|"
    r"authorization|bearer|secret|client[_-]?secret|password|passwd|pwd|pass|sig|signature|"
    r"x-amz-signature|x-amz-credential|x-amz-security-token|session|sessionid|code)$")
_URL_IN_TEXT = re.compile(r"(?i)\b[a-z][a-z0-9+.-]{0,30}://[^\s\"'<>`]+")
_PAIR_IN_TEXT = re.compile(r"([?&#](?:amp;)?)([\w.~%-]{1,64})=([^&#\s\"'<>`]+)")   # also in "/cb?token=x"
_PCT = re.compile(r"%[0-9A-Fa-f]{2}")


def scrub_url(url: str) -> str:
    """url without userinfo (user:password@) and with credential-like values masked in the
    query and in the fragment, where sign-in redirects put them."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    def scrub(query):
        pairs = parse_qsl(query, keep_blank_values=True) if "=" in query else ()
        if not any(_CREDENTIAL_PARAMS.match(k) for k, _ in pairs):
            return query
        return urlencode([(k, "[secret]" if _CREDENTIAL_PARAMS.match(k) else v) for k, v in pairs], safe="[]")
    try:
        p = urlsplit(url)
        new = (p.scheme, p.netloc.rpartition("@")[2], p.path, scrub(p.query), scrub(p.fragment))
        return url if new == tuple(p) else urlunsplit(new)
    except ValueError:
        return re.sub(r"//[^/\s]*@", "//", url)


def _scrub_pair(m) -> str:
    from urllib.parse import unquote
    return f"{m.group(1)}{m.group(2)}=[secret]" if _CREDENTIAL_PARAMS.match(unquote(m.group(2))) else m.group(0)


def _secret_forms(secret: str) -> set:
    """The ways a secret value shows up in text: as is, URL-encoded (any safe set, upper or
    lower hex) and JSON-escaped."""
    from urllib.parse import quote, quote_plus
    forms = {secret, quote(secret), quote(secret, safe=""), quote_plus(secret),
             quote_plus(secret, safe=""), json.dumps(secret)[1:-1],
             json.dumps(secret, ensure_ascii=False)[1:-1]}
    forms |= {_PCT.sub(lambda m: m.group(0).lower(), f) for f in list(forms)}
    return {f for f in forms if f}


def mask_secrets(text, secrets) -> str:
    """text with URLs scrubbed (scrub_url), relative ones too, and every secret value, in each
    of its encoded forms, replaced by [secret]."""
    text = str(text if text is not None else "")
    if "://" in text:
        text = _URL_IN_TEXT.sub(lambda m: scrub_url(m.group(0)), text)
    if "=" in text:
        text = _PAIR_IN_TEXT.sub(_scrub_pair, text)
    for secret in secrets or ():
        for form in sorted(_secret_forms(secret), key=len, reverse=True):
            text = text.replace(form, "[secret]")
    return text


def printable(text: str) -> str:
    """Text from servers and pages (headers, redirect targets, error bodies) made safe for
    a terminal and a log file: control characters, escape sequences and bidi overrides
    become "?"; line breaks stay, because messages such as a logged query use them."""
    s = text if isinstance(text, str) else str(text)
    return "".join(ch if ch.isprintable() or ch == "\n" else "?" for ch in s)


class RunLog:
    """Tiny line logger: storage/runs/<id>.log plus an optional stream."""

    def __init__(self, path, stream=None):
        self.path = path
        self.stream = stream
        self.secrets: list = []          # values replaced by [secret] in every line
        self._lock = threading.Lock()

    def _write(self, level, msg):
        msg = printable(mask_secrets(msg, self.secrets))
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S")
        line = f"{ts} {level:5s} {msg}"
        with self._lock:
            with contextlib.suppress(OSError):      # a disk that refuses is told by whoever stores data
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            if self.stream is not None:
                print(line, file=self.stream, flush=True)

    def info(self, msg):
        self._write("INFO", msg)

    def warning(self, msg):
        self._write("WARN", msg)

    def error(self, msg):
        self._write("ERROR", msg)


# Run options: how a run is executed, not what the actor does. They may be given on the
# command line, as API query parameters, in a task, or as top-level keys of the input
# (where they are taken out before the input is validated against the actor's schema).
RUN_OPTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "timeoutSecs": {"type": "number", "minimum": 0,
                        "description": "Stop the run after this many seconds (0 = no limit); "
                                       "it ends TIMED-OUT and keeps what it stored"},
        "maxItems": {"type": "integer", "minimum": 1,
                     "description": "Stop cleanly once this many items are stored (the run "
                                    "SUCCEEDS with exactly that many)"},
        "maxRequests": {"type": "integer", "minimum": 1,
                        "description": "Stop cleanly after this many HTTP requests"},
        "maxBytes": {"type": "integer", "minimum": 1,
                     "description": "Stop cleanly after downloading this many bytes"},
        "checks": {"type": "object",
                   "description": "Conditions checked after the run, e.g. {\"minItems\": 1, "
                                  "\"fieldFillRate\": {\"email\": 0.5}} (see ww_scraper/checks.py)"},
        "datasetName": {"type": "string", "maxLength": 64,
                        "description": "Also append this run's items to the named dataset, "
                                       "which is kept across runs and never purged"},
        "purpose": {"type": "string", "enum": ["search", "ai-input", "ai-train", "tdm"],
                    "description": "What the content is for. Pages whose published usage signals "
                                   "(Content-Usage, Content-Signal, TDMRep, noai, AI crawler groups) "
                                   "rule it out are not stored; they are listed in EXCLUDED"},
        "archive": {"type": "boolean",
                    "description": "Keep the pages as they were served in a WARC file, so the run can be "
                                   "replayed offline and verified. Personal data in them is not masked"},
        "archiveMaxMb": {"type": "integer", "minimum": 1, "maximum": 1000000,
                         "description": "Stop adding to the archive at this size (default 1024); the run goes on "
                                        "and the archive is marked incomplete"},
        "requireSignal": {"type": "boolean",
                          "description": "With purpose: also leave out pages that publish no signal "
                                         "permitting it (silence is not permission)"},
    },
}
STATUS_MESSAGE_MAX = 500
BUDGETS = {"maxItems": "items", "maxRequests": "requests", "maxBytes": "bytes"}
# what the runs started with ctx.call_actor() did: it counts against the caller's budgets and in its checks
CALLED = {"requests": "calledRequests", "bytes": "calledBytes", "addresses": "calledAddresses", "failed": "calledFailed"}
GAUGES = ("concurrency",)               # of the counters of a run: what is, not how many there were
UNKNOWN_PAGE = 100_000                  # bytes a page is taken for, before a run has read any
MOST_LISTED = 1000                      # entries of FAILED_REQUESTS and of EXCLUDED
STOPPED = "stopped at "                 # begins the message of a run that a budget ended
MAX_CALL_DEPTH = 4                      # ctx.call_actor() nesting: a run calling itself stops here
MAX_STUMBLES = 3                        # pages from the start on which an actor may raise, before it counts as broken
STATE_KEY = "STATE"
STATE_PERSIST_SECS = 60.0

# run id -> secret input values of a prepared run, kept in memory only. A run that is
# prepared but never executed (aborted while waiting for a slot) drops its entry through
# discard_secrets(); the cap bounds what any other path could leave behind.
_SECRETS: dict = {}
_SECRETS_MAX = 1024
_SECRETS_LOCK = threading.Lock()


def _hold_secrets(run_id, held) -> None:
    with _SECRETS_LOCK:
        _SECRETS.pop(run_id, None)
        _SECRETS[run_id] = held
        while len(_SECRETS) > _SECRETS_MAX:      # oldest first (dicts keep insertion order)
            _SECRETS.pop(next(iter(_SECRETS)))


def discard_secrets(run_id) -> None:
    """Forget the secret input values of a prepared run that will not be executed."""
    with _SECRETS_LOCK:
        _SECRETS.pop(run_id, None)
# run id -> RunContext of every run executing in this process (for abort requests)
_LIVE: dict = {}
_LIVE_LOCK = threading.Lock()


def split_options(actor, data, options=None, lang=None):
    """(input without run options, validated options). Keys the actor's own schema
    declares stay in the input."""
    opts = dict(options or {})
    if isinstance(data, dict):
        own = actor.input_schema.get("properties", {})
        data = dict(data)
        for key in RUN_OPTIONS_SCHEMA["properties"]:
            if key in data and key not in own:
                value = data.pop(key)
                if opts.get(key) is None:
                    opts[key] = value
    clean = {k: v for k, v in opts.items() if v is not None}
    clean, errors = validate_input({"properties": RUN_OPTIONS_SCHEMA["properties"]}, clean, lang)
    clean = {k: v for k, v in clean.items() if k in opts}
    if "checks" in clean:
        from .checks import validate as validate_checks
        errors += validate_checks(clean["checks"])
    if clean.get("datasetName"):
        try:
            check_name(clean["datasetName"])
        except ValueError as e:
            errors.append(f"datasetName: {e}")
    if clean.get("archiveMaxMb") and not clean.get("archive"):
        errors.append("archiveMaxMb: needs archive")
    if clean.get("requireSignal") and not clean.get("purpose"):
        errors.append("requireSignal: needs a purpose")
    if clean.get("purpose") and not actor.usage_gate:
        errors.append(f"purpose: {actor.name} does not read usage signals, so it cannot honour one")
    return data, clean, errors


class RunDataset(Dataset):
    """The run's own dataset. Called with a name, returns that named dataset instead:
    ctx.dataset.push(...) writes to this run, ctx.dataset("leads").push(...) to the named
    one, with the same PII redaction as ctx.push_data."""

    def __init__(self, ctx, root, dataset_id):
        super().__init__(root, dataset_id)
        self._ctx = ctx

    def __call__(self, name=None):
        if name is None:
            return self
        return _NamedDataset(self._ctx, self._ctx.storage.root, check_name(name))


class _NamedDataset(Dataset):
    def __init__(self, ctx, root, dataset_id):
        super().__init__(root, dataset_id)
        self._ctx = ctx

    def push(self, items) -> int:
        if isinstance(items, dict):
            items = [items]
        if self._ctx.redact:
            items = [redact_obj(i) for i in items]
        return super().push(items)


class RunKeyValueStore(KeyValueStore):
    """The run's own key-value store; ctx.kv("name") opens a named one."""

    def __init__(self, ctx, root, store_id):
        super().__init__(root, store_id)
        self._ctx = ctx

    def __call__(self, name=None):
        return self if name is None else self._ctx.storage.named_kv(name)


class RunRequestQueue(RequestQueue):
    """The run's own request queue; ctx.queue("name") opens a named one.
    What the run learned from a page goes into one line of the journal with the mark that the page is
    done: a run that is killed has of each page all or nothing."""

    def __init__(self, ctx, root, queue_id):
        super().__init__(root, queue_id)
        self._ctx = ctx

    def __call__(self, name=None):
        return self if name is None else self._ctx.storage.named_queue(name)

    def mark_handled(self, request, error="", page=None, *, kept=None, **more) -> None:
        super().mark_handled(request, error, page, kept=self._ctx.learned() if kept is None else kept, **more)

    def mark_done(self, value, *, kept=None, **more) -> None:
        super().mark_done(value, kept=self._ctx.learned() if kept is None else kept, **more)


class Counts(dict):
    """What RunContext.counts() returns."""

    def __init__(self, ctx, start):
        super().__init__(copy.deepcopy(start))
        self._ctx = ctx

    def add(self, **numbers) -> None:
        """Add numbers, or {name: number}, under the names given to ctx.counts(). True counts as 1."""
        unknown = sorted(set(numbers) - set(self))
        if unknown:
            raise KeyError(f"not among the names of ctx.counts(): {', '.join(unknown)}")
        self.take(numbers)
        _add_up(self._ctx._counted, numbers, new=True)

    def take(self, numbers: dict) -> None:
        _add_up(self, {name: n for name, n in numbers.items() if name in self})


def _add_up(to: dict, numbers: dict, new: bool = False) -> None:
    """new: without the zeros, which nobody has to write down."""
    for name, n in numbers.items():
        if isinstance(n, dict):
            if n or not new:
                _add_up(to.setdefault(name, {}), n, new)
        elif n or not new:
            to[name] = to.get(name, 0) + n


class RunContext:
    """Everything an actor needs: input, storages, log, polite session, stats."""

    def __init__(self, run_id, actor, input, storage: Storage, *, allow_loopback=False,
                 log_stream=None, abort_event=None, record=None, parent=None, allow_hosts=None,
                 replay=None):
        self.run_id = run_id
        self.actor = actor
        self.input = input
        self.storage = storage
        self.dataset = RunDataset(self, storage.root, run_id)
        self.kv = RunKeyValueStore(self, storage.root, run_id)
        self.queue = RunRequestQueue(self, storage.root, run_id)
        self.log = RunLog(storage.log_path(run_id), log_stream)
        self.log_stream = log_stream
        self.allow_loopback = bool(allow_loopback)
        self.redact = bool(input.get("redactPii", True))
        self.session = PoliteSession(MIN_INTERVAL_FLOOR, self.allow_loopback)
        self.abort_event = abort_event or threading.Event()
        self.stats_lock = threading.Lock()
        self.session.limiter.check = self.check_stop
        self.session.limiter.left = lambda: self.remaining_secs
        self.session.limiter.count = self.tally
        self.parent = parent
        self.depth = parent.depth + 1 if parent is not None else 0
        # hosts the run may fetch from (subdomains included): None = any public host, an empty set = none.
        # A called run keeps the allowlist of the run that called it.
        if allow_hosts is None and parent is not None:
            allow_hosts = parent.allow_hosts
        self.allow_hosts = self.session.allow_hosts = host_list(allow_hosts)
        self.record = record if record is not None else {"id": run_id}
        self.timed_out = False
        self.deadline = None             # time.monotonic() value, or None
        opts = self.record.get("options") or {}
        self.budgets = {k: opts[k] for k in BUDGETS if opts.get(k)}
        # a called run serves the purpose of the run that called it
        self.purpose = opts.get("purpose") or ""
        self.require_signal = bool(opts.get("requireSignal"))
        # one archive for a run and everything it calls
        self.replay = parent.replay if parent is not None else replay
        if self.replay is not None:
            self.session.offline = "replay: this actor asked the network directly, not through ctx.crawler()"
        self.archive = parent.archive.of(run_id) if parent is not None and parent.archive is not None else None
        if parent is None and replay is None and opts.get("archive"):
            from .archive import ArchiveWriter, archive_dir
            self.archive = ArchiveWriter(archive_dir(storage, run_id), run_id, self.mask, actor.name,
                                         max_bytes=int(opts.get("archiveMaxMb") or 0) * 1024 * 1024, log=self.log)
            self.log.warning("archive: pages are kept as served, personal data in them is not masked")
        self.budget_hit = ""             # "maxItems=100" once a budget stopped the run
        # a resumed run is one run: what its earlier parts stored, counted and failed at still holds
        self.resumed = bool(self.record.get("resumedFrom"))
        if self.resumed and self.queue.for_now is not None:
            self.dataset.go_back(self.queue.for_now)
            self.queue.go_on()
        self.stored_before = self.dataset.count() if self.resumed else 0
        self.before = {k: v for k, v in (self.record.get("stats") or {}).items()
                       if isinstance(v, (int, float)) and not isinstance(v, bool)} if self.resumed else {}
        if self.resumed:
            self.before["items"] = self.record["itemCount"] = self.stored_before
        # where the dataset ended with the last page that was done, and what is stored behind that, of the page
        # it was at when it stopped: a record that is the same is not stored a second time
        self._clean = self.queue.stored or 0
        self._twice = self._half_done() if self.resumed else collections.Counter()
        self._to_ask = {k for k, mark in self.queue.done.items() if mark.get("again")} if self.resumed else set()
        self._asked_again = False
        self._calls = list(self.record.get("childRunIds") or ()) if self.resumed else []
        # the records of the runs this part called, in order; also when a call did not come back
        # because this run was to stop
        self.called: list = []
        # of the page or value at hand
        self._note = None
        self._counted: dict = {}
        self._new: dict = {"failures": [], "excluded": [], "known": []}
        self._known = None               # keys of first_time(), of the whole run
        self.cut = False                 # maxItems left out a part of what it gave
        self.taken = 0                   # how many items given to push_data the dataset holds
        self._state = None
        self._strange: set = set()       # types in it that JSON has not
        self._state_key = STATE_KEY
        self._state_timer = None
        self._state_lock = threading.Lock()
        self._state_done = False
        self._rec_lock = threading.Lock()
        self.failures: list = self._listed("FAILED_REQUESTS", "failures")
        self.managed = self.stored_before > 0       # the actor has handled one page at least
        self.first_stumble = ""          # what it raised on the first page it could not handle
        self.stats = {"requests": 0, "retries": 0, "robotsBlocked": 0, "ssrfBlocked": 0,
                      "addresses": 0, "failed": 0, "pages": 0, "bytes": 0, "items": 0, "rendered": 0,
                      "renderFailed": 0, "throttled": 0}
        self.excluded: list = self._listed("EXCLUDED", "excluded")
        self.before["failed"] = max(self.before.get("failed", 0), len(self.failures))
        self._told = {(name, x["url"], x["reason"]) for name in ("failures", "excluded") for x in getattr(self, name)}

    def _listed(self, record: str, name: str) -> list:
        """What earlier parts of this run found: they wrote it there when they ended, and to the journal page by
        page, for the case that they were killed."""
        if not self.resumed:
            return []
        kept = self.kv.get(record)
        rows = list(kept) if isinstance(kept, list) else []
        for mark in (*self.queue.marks.values(), *self.queue.done.values()):
            rows += mark.get(name) or ()
        out: dict = {}
        for x in rows:
            if isinstance(x, dict) and isinstance(x.get("url"), str) and isinstance(x.get("reason"), str):
                out.setdefault((x["url"], x["reason"]), x)
        return list(out.values())[:MOST_LISTED]

    def _half_done(self) -> collections.Counter:
        """The records stored after the last page that was done, as a multiset of their fingerprints. Empty
        when nobody knows which they are: a version before 2.0 marked pages as done without that."""
        if self.queue.stored is None and self.queue.handled_count:
            return collections.Counter()
        return collections.Counter(map(_print, self.dataset.since(self._clean)))

    @property
    def aborted(self) -> bool:
        if self.abort_event.is_set() or (self.parent is not None and self.parent.aborted):
            return True
        self.budget_hit = self.budget_hit or self.spent()
        return bool(self.budget_hit)

    def used_up(self, key: str) -> bool:
        """Is nothing left of this budget?"""
        return key in self.budgets and self._budget_used(key) >= self.budgets[key]

    @property
    def full(self) -> bool:
        """maxItems are stored: of what is found now, nothing would be."""
        return self.used_up("maxItems")

    def spent(self, running: int = 0) -> str:
        """The budget that has no room for one more page beside those that are being fetched, as "maxRequests=8"."""
        for key, limit in self.budgets.items():
            used = self._budget_used(key)
            if running and key == "maxRequests":        # as many as the pages before: a browser asks for more than the page
                used += running * max(1, self.stats["requests"] // max(1, self.stats["addresses"]))
            elif running and key == "maxBytes":         # as large as the pages before
                used += running * (self.stats["bytes"] // self.stats["requests"] if self.stats["bytes"] else UNKNOWN_PAGE)
            if used >= limit:
                return f"{key}={limit}"
        return ""

    def _budget_used(self, key) -> int:
        """maxItems counts what the dataset of the run holds, also from before a resume; the others count this part."""
        name = BUDGETS[key]
        return self.stored if key == "maxItems" else self.stats.get(name, 0) + self.stats.get(CALLED[name], 0)

    def _called_budgets(self, name, input, options) -> dict:
        """options for a called run: of requests and bytes it gets at most what is left of this run's
        budget. Without that a pipeline step would run unbounded under a capped run. A lower budget asked
        for in options or as a run option in input is kept. maxItems is not passed on: what a called run
        stores is what this one works with, and nobody but the actor knows how much of it that takes."""
        options = dict(options or {})
        actor = get_actor(name)
        own_props = actor.input_schema.get("properties", {}) if actor is not None else {}
        for key, limit in self.budgets.items():
            if key == "maxItems":
                continue
            cap = max(1, limit - self._budget_used(key))
            own = options.get(key)
            if own is None and isinstance(input, dict) and key not in own_props:
                own = input.get(key)
            if own is None:
                options[key] = cap
            elif isinstance(own, int) and not isinstance(own, bool) and own > 0:
                options[key] = min(own, cap)
            # anything else is left as given, for the called run's validation to refuse
        if self.purpose:
            options["purpose"] = self.purpose
            options["requireSignal"] = self.require_signal or bool(options.get("requireSignal"))
        return options

    def check_abort(self, during: str = ""):
        """during: what a budget that is used up breaks off, for the message of the run."""
        if self.aborted:
            if during and self.budget_hit:
                self.budget_hit = f"{self.budget_hit.split()[0]} {during}"
            raise RunAborted("run timed out" if self.timed_out else "run aborted")

    def check_stop(self):
        """Like check_abort, but a budget that is used up does not count: the last request it
        allows still goes out."""
        if self.abort_event.is_set():
            raise RunAborted("run timed out" if self.timed_out else "run aborted")
        if self.parent is not None:
            self.parent.check_stop()

    @property
    def timed_out_chain(self) -> bool:
        """This run, or a run that called it, ran out of time."""
        return self.timed_out or (self.parent is not None and self.parent.timed_out_chain)

    def recall(self) -> None:
        """What earlier runs left for this one: into the archive, or back from it in a replay."""
        if self.replay is not None:
            if not self.actor.replayable:
                raise RuntimeError(f"{self.actor.name} depends on more than the pages it read, so it cannot be replayed")
            self.replay.recall(self.storage, self.actor.memory(self.input))
        elif self.archive is not None and not self.resumed:
            self.archive.remember(self.storage, self.actor.memory(self.input))

    def call_actor(self, name, input=None, *, options=None, timeout_secs=None) -> dict:
        """Run another actor now, in this process, and return its final run record.

        The called run gets its own run id and unnamed storages (read its items with
        ctx.storage.dataset(rec["defaultDatasetId"])), the same loopback switch and log
        stream, and never outlives this run's timeout. Aborting this run stops it too.
        A called run that fails is returned, not raised: check rec["status"].
        In a resumed run, a call that an earlier part made with the same input is not made again: its run is
        returned, and if it had not come to its end, it goes on first."""
        self.check_abort()
        if self.depth + 1 > MAX_CALL_DEPTH:
            raise RuntimeError(f"call_actor: nesting deeper than {MAX_CALL_DEPTH} runs")
        if timeout_secs is not None:
            options = dict(options or {}, timeoutSecs=timeout_secs)
        before = self._called_before(name, input)
        if before and before["status"] == "SUCCEEDED" and not (before.get("statusMessage") or "").startswith(STOPPED):
            self.log.info(f"call {name}: run {before['id']} of an earlier part, {before.get('itemCount')} items")
            self.called.append(before)
            return before
        rec = prepare_run(name, input, self.storage, run_id=before and before["id"],
                          options=self._called_budgets(name, input, options))
        rec["parentRunId"] = self.run_id
        self.storage.save_run(rec)
        if before is None:
            with self._rec_lock:
                self.record.setdefault("childRunIds", []).append(rec["id"])
            self.stats["calledRuns"] = self.stats.get("calledRuns", 0) + 1
        self.log.info(f"call {rec['actId']}: run {rec['id']} {'goes on' if before else 'started'}")
        self.called.append(rec)
        was = dict(rec["stats"])
        rec = execute_run(rec, self.storage, allow_loopback=self.allow_loopback,
                          log_stream=self.log_stream, parent=self)
        for name, called in CALLED.items():
            more = sum(rec["stats"].get(k, 0) - was.get(k, 0) for k in (name, called))
            if more:
                self.stats[called] = self.stats.get(called, 0) + more
        self.log.info(f"call {rec['actId']}: run {rec['id']} {rec['status']} items={rec['itemCount']}"
                      + (f" ({rec['statusMessage']})" if rec["status"] != "SUCCEEDED" else ""))
        self._save_record()
        self.check_stop()            # this run's own timeout or abort wins over carrying on
        return rec

    def _called_before(self, name, input):
        """In a resumed run: the record of the run that an earlier part started with this very call, or None."""
        actor = get_actor(name)
        if not self._calls or actor is None:
            return None
        data = validate_input(actor.input_schema, split_options(actor, input)[0])[0]
        for key in secret_fields(actor.input_schema):
            data.pop(key, None)
        data = json.loads(jsontext.encode(data))
        for run_id in self._calls:
            rec = self.storage.load_run(run_id)
            if rec and rec.get("actId") == actor.name and self.storage.kv(run_id).get("INPUT") == data:
                self._calls.remove(run_id)
                return rec
        return None

    @property
    def remaining_secs(self):
        """Seconds left before this run (or the run that called it) times out, or None."""
        own = None if self.deadline is None else max(0.0, self.deadline - time.monotonic())
        up = self.parent.remaining_secs if self.parent is not None else None
        return min((x for x in (own, up) if x is not None), default=None)

    def tally(self, name: str, n: int) -> None:
        with self.stats_lock:
            self.stats[name] += n

    # -- a run in parts -----------------------------------------------------------------
    def total_stats(self) -> dict:
        """The counters of the whole run: of this part and of those before it was resumed."""
        out = {k: v for k, v in self.before.items() if v}
        for key, value in list(self.stats.items()):
            counts = isinstance(value, (int, float)) and key not in GAUGES
            out[key] = out.get(key, 0) + value if counts else value
        return out

    def pending(self, values, *, stop: bool = True):
        """The values one by one, without those that an earlier part of this run has done: for an actor that
        works through a list. Each time it looks whether the run is to stop. A value is done when the loop
        asks for the next one, so a run that is stopped and resumed goes on with the value it was at. Values
        that failed for a reason that may pass, and gave nothing, come once more in a resumed run.

            for url in ctx.pending(ctx.input["startUrls"]):
                ctx.push_data(look_at(url))

        Values are told apart by their text, in all lists of a run.
        stop=False: for work that needs no request, such as storing what is known already; it goes on
        although the run is to stop."""
        from .crawler import may_pass
        by_key = {str(v): v for v in values}
        again = [k for k in by_key if k in self._to_ask]
        self._to_ask.difference_update(again)
        self._forget([self.queue.done.pop(k) for k in again])
        for key in [*(k for k in by_key if k not in self.queue.done and k not in again), *again]:
            if stop:
                self.check_abort()
            self.begin()
            taken = self.taken
            yield by_key[key]
            if self.cut:                        # what maxItems left out of it, a resumed run stores
                self.check_abort()
            failed = next((f["reason"] for f in self._new["failures"]), "") if self.taken == taken else ""
            self.queue.mark_done(key, again=may_pass(failed))

    def for_now(self) -> None:
        """For an actor that is stopped in the middle of its work and stores what it knows so far, although it would
        have known more later. What the run stores, counts and notes from here on holds only until it is resumed:
        then that is taken back, and the run goes on from where it was when this was called.

            try:
                ctx.crawler().crawl(urls, on_page)
            except BaseException:
                ctx.for_now()
                raise
            finally:
                ctx.push_data(summary_of(ctx.notes()))"""
        self.queue.begin_for_now(self.dataset.size())

    @property
    def stored_for_now(self) -> int:
        """How many items at the end of the dataset are there for now only."""
        return 0 if self.queue.for_now is None else sum(1 for _ in self.dataset.since(self.queue.for_now))

    def begin(self) -> None:
        """A page or a value is handed to the actor: from here on, what it notes and what fails belongs to it."""
        self._note = None
        self._counted = {}
        self._new["failures"] = []

    def note(self, data) -> None:
        """Remember something about the page or value at hand, as JSON: one note for each, the last one counts.
        It is written down together with the mark that the page is done, so neither is there without the
        other, whatever happens to the run. ctx.notes() gives them back, also in a resumed run."""
        self._note = json.loads(jsontext.encode(data))

    def notes(self) -> list:
        """The notes of the whole run, also from before a resume: those about pages of the crawl, then those
        about values, each in the order they were made. Without those of pages and values that a resumed run
        is still to ask again."""
        return [mark["note"] for mark in self._marks() if "note" in mark]

    def _marks(self) -> list:
        self.ask_failed_again()
        return [*self.queue.marks.values(), *(mark for key, mark in self.queue.done.items() if key not in self._to_ask)]

    def counts(self, **start) -> "Counts":
        """Numbers of the whole run, for its OUTPUT: a dict with these names that begins with what earlier parts
        of the run have counted.

            count = ctx.counts(pages=0, types={})
            ...
            count.add(pages=1, types={"Product": 2})        # in on_page(), or in a loop over ctx.pending()
            ...
            ctx.set_value("OUTPUT", count)

        What is added is written down with the mark that the page or value at hand is done: a run that is
        killed and resumed counts every page once."""
        out = Counts(self, start)
        for mark in self._marks():
            out.take(mark.get("counts") or {})
        return out

    def first_time(self, *keys) -> bool:
        """For records that stand on several pages: False when one of these keys (JSON values) came up in this
        run before, on this page or another one, also before a resume."""
        if self._known is None:
            self._known = {key for mark in self._marks() for key in mark.get("known") or ()}
        marks = {hashlib.blake2b(jsontext.encode(key), digest_size=8).hexdigest() for key in keys}
        if marks & self._known:
            return False
        self._known |= marks
        self._new["known"] += sorted(marks)
        return True

    @property
    def stored(self) -> int:
        """How many records this run has stored, also before a resume."""
        return self.stored_before + self.stats["items"]

    def learned(self) -> dict:
        """What came up since the last page was done, for the mark of this one."""
        if self.taken or not self._twice:       # else the page it was at when it stopped is still to come
            self._clean = self.dataset.size()
        out = {"stored": self._clean}
        if self._note is not None:
            out["note"], self._note = self._note, None
        if self._counted:
            out["counts"], self._counted = self._counted, {}
        with self._rec_lock:
            out.update((name, rows) for name, rows in self._new.items() if rows)
            self._new = {"failures": [], "excluded": [], "known": []}
        return out

    def ask_failed_again(self) -> None:
        """In a resumed run: put the pages back that failed for a reason that may pass, a server that was
        down or a connection that was lost."""
        if not self.resumed or self._asked_again:
            return
        self._asked_again = True
        self._forget(self.queue.ask_again())

    def _forget(self, marks: list) -> None:
        """These pages are asked again: that they failed counts no more."""
        gone = {(x["url"], x["reason"]) for mark in marks for x in mark.get("failures") or ()}
        if gone:
            self.failures = [x for x in self.failures if (x["url"], x["reason"]) not in gone]
            self.before["failed"] = max(len(self.failures), self.before["failed"] - len(gone))
            self.before["addresses"] = max(0, self.before.get("addresses", 0) - len(gone))
            self._told.difference_update([("failures", *x) for x in gone])
            self.set_value("FAILED_REQUESTS", self.failures)
        if marks:
            self.log.info(f"{len(marks)} address(es) that had failed are asked again")

    # -- the run record -----------------------------------------------------------------
    def _save_record(self) -> None:
        """Write the live record: RUNNING, or ABORTING / TIMING-OUT once a stop was asked."""
        with self._rec_lock:
            rec = self.record
            if rec.get("status") in ("RUNNING", "ABORTING", "TIMING-OUT"):
                if self.abort_event.is_set():
                    rec["status"] = "TIMING-OUT" if self.timed_out else "ABORTING"
                rec["itemCount"] = self.dataset.count()
                rec["stats"] = self.total_stats()
                self.storage.save_run(rec)

    def mask(self, text) -> str:
        """text with this run's secret input values replaced by [secret], as in the log.
        Everything stored on the run record (status message, failures) goes through it,
        since the record is served by the API, MCP and webhooks."""
        return mask_secrets(text, self.log.secrets)

    def set_status_message(self, text) -> None:
        """Tell whoever watches the run what it is doing ("12/40 boards read"). Stored on
        the run record at once, shown by `ww-scraper runs`, the API and the console."""
        text = self.redact_text(self.mask(text))[:STATUS_MESSAGE_MAX]
        self.record["statusMessage"] = text
        self._save_record()

    def request_abort(self, timed_out: bool = False) -> None:
        if timed_out and not self.abort_event.is_set():
            self.timed_out = True
        self.abort_event.set()
        self._save_record()

    # -- actor state ------------------------------------------------------------------
    def use_state(self, default=None, key: str = STATE_KEY, persist_secs: float = STATE_PERSIST_SECS) -> dict:
        """A dict the actor may change freely. It is saved to the run's key-value store
        under `key` every persist_secs seconds and when the run ends in any status
        (aborted, timed out or failed too), and loaded back when the run is resumed.
        It is saved as JSON: a set comes back as a list, a date as text (the log says so)."""
        if self._state is None:
            self._state_key = key
            saved = self.kv.get(key)
            self._state = saved if isinstance(saved, dict) else dict(default or {})
            if persist_secs and persist_secs > 0:
                self._schedule_persist(float(persist_secs))
        return self._state

    def _schedule_persist(self, every: float) -> None:
        def tick():
            try:
                self.persist_state()
            except Exception as e:  # noqa: BLE001 - it is tried again, and once more when the run ends
                self.log.warning(f"state not saved: {_reason(self.storage, e)}")
            self._schedule_persist(every)
        with self._state_lock:
            if not self._state_done:
                self._state_timer = threading.Timer(every, tick)
                self._state_timer.daemon = True
                self._state_timer.start()

    def persist_state(self) -> None:
        if self._state is None:
            return
        strange = set()

        def plain(value):
            strange.add(type(value).__name__)
            return list(value) if isinstance(value, (set, frozenset)) else str(value)
        for _ in range(5):
            try:
                data = json.loads(json.dumps(self._state, default=plain))
                break
            except RuntimeError:             # changed by the actor while copying: try again
                time.sleep(0.01)
        else:
            return
        if strange - self._strange:
            self._strange |= strange
            self.log.warning(f"state: JSON has no {', '.join(sorted(strange))}: after a resume they are lists or text")
        self.kv.set(self._state_key, data)

    def _stop_state(self) -> None:
        with self._state_lock:
            self._state_done = True
            if self._state_timer is not None:
                self._state_timer.cancel()

    def push_data(self, items) -> int:
        """Store items: a dict, or any number of them. With a dataset_schema on the actor, every item
        is checked first and one invalid item rejects the whole push (SchemaValidationError).
        Returns how many of them the dataset holds: with maxItems it may be fewer than given. A resumed run
        reads the page once more that it was at when it stopped, and what was stored of it is not stored
        again. Two records are the same when all their fields are, except crawledAt."""
        items = [items] if isinstance(items, dict) else list(items)
        fields = (self.actor.dataset_schema or {}).get("fields") if self.actor is not None else None
        if fields:
            from .schema import SchemaValidationError, check
            errors = [e for i, it in enumerate(items) for e in check(fields, it, f"item[{i}]")]
            if errors:
                self.stats["invalidItems"] = self.stats.get("invalidItems", 0) + len(items)
                raise SchemaValidationError(errors)
        if self.redact:
            items = [redact_obj(i) for i in items]
        given = len(items)
        if self._twice:
            items = [i for i in items if not self._is_stored(i)]
        had = given - len(items)
        if "maxItems" in self.budgets:
            room = max(0, self.budgets["maxItems"] - self._budget_used("maxItems"))
            self.cut = self.cut or len(items) > room
            items = items[:room]
        n = self.dataset.push(items)
        self.stats["items"] += n
        self.taken += n + had
        return n + had

    def _is_stored(self, item) -> bool:
        """In a resumed run: this record is among those that were stored of the page before it stopped."""
        key = _print(item)
        times = self._twice.pop(key, 0)
        if times > 1:
            self._twice[key] = times - 1
        return times > 0

    def redact_text(self, text):
        return redact_pii(text) if self.redact else text

    def set_value(self, key, value, content_type=None):
        schema = self.actor.kv_schema if self.actor is not None else None
        if schema:
            from .schema import SchemaValidationError, check_record
            ctype = content_type or ("application/octet-stream" if isinstance(value, bytes)
                                     else "text/plain" if isinstance(value, str) else "application/json")
            errors = check_record(schema, key, value, ctype)
            if errors:
                raise SchemaValidationError(errors)
        self.kv.set(key, value, content_type)

    def record_failure(self, url, reason):
        if str(reason).startswith(("usage: ", "noindex: ")):
            return                      # not a failure: listed in EXCLUDED
        entry = {"url": brief(self.mask(url)), "reason": printable(self.mask(reason))}
        self.stats["failed"] += self._list("failures", entry)
        self.log.warning(f"{entry['url']}: {reason}")

    def _list(self, name: str, entry: dict) -> bool:
        """False for what an earlier part of the run has listed already."""
        key = (name, entry["url"], entry["reason"])
        with self._rec_lock:
            for rows in (self._new[name], *([] if key in self._told else [getattr(self, name)])):
                if len(rows) < MOST_LISTED:
                    rows.append(entry)
            new = key not in self._told
            self._told.discard(key)
        return new

    def stumbled(self, url, error) -> bool:
        """The actor raised an exception on one of many pages. True: that costs the page, not the run.
        False when it has managed none so far and this is the third: then it is not the page."""
        self.stats["actorErrors"] = self.stats.get("actorErrors", 0) + 1
        what = f"{type(error).__name__}: {error}"
        self.first_stumble = self.first_stumble or what
        if not self.managed and self.stats["actorErrors"] >= MAX_STUMBLES:
            return False
        self.log.error("".join(traceback.format_exception(error)))
        self.record_failure(url, f"the actor could not handle this page: {what}")
        return True

    def record_excluded(self, url, reason, decision=None):
        """A page left out because of the run's purpose, or because it is marked noindex: listed in the EXCLUDED record."""
        entry = {"url": brief(self.mask(url)), "reason": printable(self.mask(reason)),
                 **({"usage": decision.to_dict()} if decision is not None else {})}
        self._list("excluded", entry)
        self.log.info(f"left out: {entry['url']}: {reason}")

    def outcome_note(self) -> tuple:
        """(failed, message) for a run that ended without an error but stored nothing useful.
        A run where no host answered is a network failure, not an empty result."""
        s = self.stats
        if s.get("unreached") and not s.get("answered"):
            return True, (f"no host answered ({s['unreached']} network failure(s)): check the connection; "
                          "ww-scraper does not use proxies from the environment")
        if self.first_stumble and not self.managed:
            return True, f"{self.first_stumble} (the actor could not handle any page)"
        pause = "not asked, their host wants a longer pause: resume the run later (see FAILED_REQUESTS)"
        if s.get("items") or self.stored_before:
            return False, ", ".join(f"{s[key]} page(s) {text}" for key, text in (
                ("actorErrors", "left out, the actor could not handle them (see FAILED_REQUESTS)"),
                ("hostPaused", pause)) if s.get(key))
        parts = [f"{s[key]} {text}" for key, text in (
            ("usageExcluded", "left out by usage signals (see EXCLUDED)"),
            ("noindex", "left out, marked noindex (see EXCLUDED)"),
            ("robotsBlocked", "refused by robots.txt"),
            ("hostPaused", pause),
            ("failed", "failed (see FAILED_REQUESTS)")) if s.get(key)]
        return False, ("nothing stored: " + ", ".join(parts)) if parts else ""

    def crawler(self, **kwargs):
        from .crawler import PoliteCrawler
        min_interval = kwargs.pop("min_interval", self.input.get("minIntervalSecs", 1.0))
        crawler = PoliteCrawler(self, min_interval=min_interval, **kwargs)
        crawler.default_concurrency = int(self.input.get("maxConcurrency", 1) or 1)
        crawler.autoscale = bool(self.input.get("autoscaleConcurrency", False))
        crawler.reads_noindex = self.actor.reads_noindex
        crawler.dedupe = not self.input.get("everyAddress", False)
        render = self.input.get("render", False)
        crawler.render = "auto" if render == "auto" else bool(render)
        inp = self.input
        crawler.browser = {"waitForSelector": inp.get("waitForSelector") or None,
                           "actions": inp.get("browserActions") or None,
                           "screenshot": inp.get("screenshot") or None,
                           "format": inp.get("screenshotFormat") or "png",
                           "pdf": bool(inp.get("pdf"))}
        if any(crawler.browser[k] for k in ("waitForSelector", "actions", "screenshot", "pdf")) and not render:
            crawler.render = True
        lang = (self.input.get("acceptLanguage") or "").strip()
        if lang:
            crawler.accept_language = lang
            crawler.session.headers["Accept-Language"] = lang
        return crawler


# --- run lifecycle ---------------------------------------------------------------------

def _print(item: dict) -> int:
    """The same number for the same record, within this process."""
    return hash(jsontext.encode({k: v for k, v in item.items() if k not in VOLATILE}, default=str))


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


def get_actor(name):
    from .actors import get_actor as _get
    return _get(name)


def prepare_run(actor_name, input=None, storage: Storage = None, run_id=None, lang=None,
                options=None, task_name=None):
    """Validate input and create (or reopen, to resume) a run record. Raises InputError
    for bad input and KeyError for an unknown actor. options: run options (see
    RUN_OPTIONS_SCHEMA); a resumed run keeps its earlier options unless given new ones."""
    storage = storage or Storage()
    actor = get_actor(actor_name)
    if actor is None:
        raise KeyError(actor_name)
    if run_id is None:
        run_id = new_id()
    elif not valid_id(run_id):
        raise InputError([f"invalid run id: {run_id!r}"])
    else:
        storage.load_run(run_id)            # brings it to its end when its process is gone
    if not liveness.hold(storage, run_id, anew=True):
        raise InputError([f"run {run_id} is still running" + ("" if liveness.held(storage, run_id) else ", in another process")])
    try:
        return _prepare(actor, storage, run_id, input, lang, options, task_name)
    except BaseException:
        liveness.release(storage, run_id)
        raise


def _prepare(actor, storage, run_id, input, lang, options, task_name) -> dict:
    prev = storage.load_run(run_id) or {}
    if prev:
        if prev.get("actId") != actor.name:
            raise InputError([f"run {run_id} belongs to actor {prev.get('actId')}"])
        if input is None:
            input = storage.kv(run_id).get("INPUT", {})
    input, opts, opt_errors = split_options(actor, input, options, lang)
    secrets = secret_fields(actor.input_schema)
    input = fill_secrets(actor, input)
    if prev:
        opts = dict(prev.get("options") or {}, **opts)
    clean, errors = validate_input(actor.input_schema, input, lang)
    if clean.get("browserActions"):
        from .render import validate_actions
        errors += validate_actions(clean["browserActions"])
    if "render" in clean and not (isinstance(clean["render"], bool) or clean["render"] == "auto"):
        errors.append('render: expected true, false or "auto"')      # 0 and 1 are not booleans here
    errors = opt_errors + errors
    if errors:
        raise InputError(errors)
    return _create(actor, storage, run_id, prev, clean, opts, secrets, task_name)


def _create(actor, storage, run_id, prev, clean, opts, secrets, task_name) -> dict:
    rec = {
        "id": run_id,
        "actId": actor.name,
        "status": "READY",
        "createdAt": prev.get("createdAt") or _now(),
        "startedAt": None,
        "finishedAt": None,
        "statusMessage": "",
        "resumedFrom": prev.get("status") if prev else None,
        "options": opts,
        "taskName": task_name or prev.get("taskName"),
        "actVersion": actor.get_version(),
        "defaultDatasetId": run_id,
        "defaultKeyValueStoreId": run_id,
        "defaultRequestQueueId": run_id,
        "stats": prev.get("stats") or {},
        "itemCount": prev.get("itemCount") or 0,
    }
    rec.update({k: prev[k] for k in ("parentRunId", "childRunIds", "appended") if prev.get(k)})
    held = {k: clean.pop(k) for k in secrets if k in clean}
    from .schema import resolve_output
    rec["output"] = resolve_output(actor.output_schema, rec)
    storage.kv(run_id).set("INPUT", clean)
    if actor.dataset_schema:
        storage.dataset(run_id).set_schema(actor.dataset_schema)
    if actor.kv_schema:
        storage.kv(run_id).set_schema(actor.kv_schema)
    storage.save_run(rec)
    if held:
        _hold_secrets(run_id, held)  # in this process only, handed to the run when it starts
    return rec


def execute_run(rec, storage: Storage = None, *, allow_loopback=False, log_stream=None,
                abort_event=None, webhooks=None, parent=None, allow_hosts=None,
                replay=None):
    """Run a prepared record to a terminal state and return the final record.
    allow_hosts: only these hosts (and their subdomains) are asked by the run; None: every public host."""
    storage = storage or Storage()
    if not liveness.hold(storage, rec["id"]):
        raise InputError([f"run {rec['id']} is still running, in another process"])
    try:
        return _execute(rec, storage, allow_loopback, log_stream, abort_event, webhooks, parent, allow_hosts, replay)
    except OSError as e:
        if not storage.refused(e):
            raise
        rec.update(status="FAILED", finishedAt=_now(), statusMessage=_reason(storage, e))
        with contextlib.suppress(OSError):
            storage.save_run(rec)
        return rec
    finally:
        liveness.release(storage, rec["id"])


def _reason(storage, e: Exception) -> str:
    """An error for the record of a run. A record can travel, so it holds no path of this computer."""
    refused = storage.refused(e)
    return f"cannot use the storage directory: {refused}" if refused else f"{type(e).__name__}: {e}"


def _failed(ctx, e: Exception) -> str:
    """The same, masked; the log of the run gets the whole error."""
    message = ctx.mask(_reason(ctx.storage, e))
    ctx.log.error(message if ctx.storage.refused(e) else traceback.format_exc())
    return message[:STATUS_MESSAGE_MAX]


def _last_writes(ctx, named, status) -> str:
    """What a run stores when it ends. A step that fails costs only itself; returns the first reason."""
    def lists():
        if ctx.failures or ctx.resumed and ctx.kv.get("FAILED_REQUESTS"):
            ctx.set_value("FAILED_REQUESTS", ctx.failures)
        if ctx.excluded:
            ctx.kv.set("EXCLUDED", ctx.excluded)

    def named_dataset():
        if named:
            # items were already redacted on the way into the run's dataset
            done = ctx.record.get("appended") or {}
            done = min(done.get("items", 0), ctx.stored_before) if done.get("datasetName") == named else 0
            later = ctx.stored_for_now if status != "SUCCEEDED" else 0
            n = ctx.storage.named_dataset(named).push(
                list(itertools.islice(ctx.dataset.iter_items(), done, ctx.dataset.count() - later)))
            ctx.record["appended"] = {"datasetName": named, "items": done + n}
            ctx.log.info(f"appended {n} item(s) to the named dataset {named}"
                         + (f"; {later} that are there for now follow when the run is resumed" if later else ""))

    reasons = []
    for step in (ctx.persist_state, lists, named_dataset):
        try:
            step()
        except Exception as e:  # noqa: BLE001 - a full disk, a state JSON cannot hold: the run ends all the same
            reasons.append(_failed(ctx, e))
    return next(iter(reasons), "")


def _execute(rec, storage, allow_loopback, log_stream, abort_event, webhooks, parent, allow_hosts, replay) -> dict:
    actor = get_actor(rec["actId"])
    clean = storage.kv(rec["id"]).get("INPUT", {})
    with _SECRETS_LOCK:
        held = _SECRETS.pop(rec["id"], {})
    for key, env in secret_fields(actor.input_schema).items():
        if key not in held and env and os.environ.get(env):
            held[key] = os.environ[env]
    clean.update(held)
    ctx = RunContext(rec["id"], actor, clean, storage, allow_loopback=allow_loopback,
                     log_stream=log_stream, abort_event=abort_event, record=rec, parent=parent,
                     allow_hosts=allow_hosts, replay=replay)
    ctx.log.secrets = [v for v in held.values() if isinstance(v, str) and len(v) >= 4]
    timeout = float((rec.get("options") or {}).get("timeoutSecs") or 0) or None
    if parent is not None and parent.remaining_secs is not None:
        # a called run never outlives the run that called it
        timeout = min(x for x in (timeout, parent.remaining_secs) if x is not None)
    rec["status"] = "RUNNING"
    rec["startedAt"] = _now()
    with _LIVE_LOCK:
        _LIVE[rec["id"]] = ctx
    timer = None
    t0 = time.monotonic()
    if timeout is not None:
        ctx.deadline = t0 + timeout
        timer = threading.Timer(timeout, ctx.request_abort, kwargs={"timed_out": True})
        timer.daemon = True
        timer.start()
    ctx.log.info(f"run {rec['id']} actor={actor.name} started"
                 + (f" timeout={timeout:g}s" if timeout is not None else ""))
    try:
        storage.save_run(rec)
        if webhooks:
            from .webhooks import dispatch
            start = "ACTOR.RUN.RESURRECTED" if rec.get("resumedFrom") else "ACTOR.RUN.CREATED"
            for line in dispatch(rec, webhooks, allow_loopback=allow_loopback, event=start):
                ctx.log.info(line)
        given = ctx.input.get("startUrls")
        if isinstance(given, list) and all(isinstance(url, str) for url in given):
            for url in given:                       # a broken address costs only itself
                if no_start(url):
                    ctx.record_failure(url, no_start(url))
                    ctx.stats["addresses"] += 1
            ctx.input["startUrls"] = [url for url in given if not no_start(url)]
        ctx.recall()
        with stoppable(ctx.check_stop):
            actor.run(ctx)
        if ctx.aborted:
            raise RunAborted("run aborted")
        status = "SUCCEEDED"
        failed, note = ctx.outcome_note()
        if failed:
            status = "FAILED"
        if note and (failed or not rec.get("statusMessage")):
            rec["statusMessage"] = note[:STATUS_MESSAGE_MAX]
    except (RunAborted, KeyboardInterrupt):
        status = "ABORTED"
    except (Exception, SystemExit) as e:  # an actor bug must end as FAILED, never crash the host
        if ctx.timed_out_chain:
            status = "ABORTED"   # the timeout cut a request short; report it as the timeout
        else:
            status = "FAILED"
            rec["statusMessage"] = _failed(ctx, e)
    finally:
        if timer is not None:
            timer.cancel()
        ctx._stop_state()
        with _LIVE_LOCK:
            _LIVE.pop(rec["id"], None)
    if status == "ABORTED" and ctx.budget_hit and not ctx.abort_event.is_set() \
            and not (parent is not None and parent.aborted):
        status = "SUCCEEDED"         # a budget is a planned, clean stop
        rec["statusMessage"] = STOPPED + ctx.budget_hit
    if status == "ABORTED":
        last = rec.get("statusMessage") or ""
        if ctx.timed_out_chain:
            status = "TIMED-OUT"
            rec["statusMessage"] = (f"timed out after {timeout or 0:g} s"
                                    + (f" (last status: {last})" if last else ""))[:STATUS_MESSAGE_MAX]
        else:
            rec["statusMessage"] = "aborted"
    not_stored = _last_writes(ctx, (rec.get("options") or {}).get("datasetName"), status)
    if not_stored:
        status, rec["statusMessage"] = "FAILED", not_stored
    with ctx._rec_lock:
        rec["status"] = status
        rec["finishedAt"] = _now()
        ctx.stats["durationMillis"] = int((time.monotonic() - t0) * 1000)
        rec["stats"] = ctx.total_stats()
        rec["itemCount"] = ctx.dataset.count()
        if ctx.stored_for_now:
            rec["itemsForNow"] = ctx.stored_for_now
        checks = (rec.get("options") or {}).get("checks")
        if checks:
            from .checks import evaluate
            rec["checks"] = evaluate(checks, rec, ctx.dataset.iter_items())
        if ctx.archive is not None and parent is None:
            from .archive import write_manifest
            rec["archive"] = ctx.archive.summary()
            try:
                rec["archive"]["root"] = write_manifest(storage, rec)
            except OSError as e:         # a full disk must not leave the run without an end
                rec["archive"].update(complete=False, reason=f"no manifest: {e.strerror or type(e).__name__}")
        try:
            storage.save_run(rec)
        except OSError as e:             # who waits for the run is told; who reads the storage finds it cut off
            rec.update(status="FAILED", statusMessage=_failed(ctx, e))
    ctx.log.info(f"run {rec['id']} finished: {rec['status']} items={rec['itemCount']}")
    for r in (rec.get("checks") or {}).get("results", []) if checks else []:
        if not r["passed"]:
            ctx.log.warning(f"check {r['check']} failed: expected {r['expected']}, got {r['actual']}")
    if webhooks:
        from .webhooks import dispatch
        for line in dispatch(rec, webhooks, allow_loopback=allow_loopback):
            ctx.log.info(line)
        if checks and not rec["checks"]["passed"]:
            for line in dispatch(rec, webhooks, allow_loopback=allow_loopback,
                                 event="ACTOR.RUN.CHECKS_FAILED"):
                ctx.log.info(line)
    return rec


def live_stats(run_id) -> dict:
    """The counters of a run executing in this process, as they are now; {} when it is not here."""
    with _LIVE_LOCK:
        ctx = _LIVE.get(run_id)
    return ctx.total_stats() if ctx is not None else {}


def any_live() -> bool:
    """Does this process execute a run? Takes no lock, for a signal handler."""
    return bool(_LIVE)


def abort_live() -> None:
    """Ask every run executing in this process to stop."""
    with _LIVE_LOCK:
        live = list(_LIVE.values())
    for ctx in live:
        if not ctx.abort_event.is_set():
            ctx.request_abort()


def request_abort(run_id) -> bool:
    """Ask a run executing in this process to stop. False when it is not running here."""
    with _LIVE_LOCK:
        ctx = _LIVE.get(run_id)
    if ctx is None:
        return False
    ctx.request_abort()
    return True


def run_actor(actor_name, input=None, storage: Storage = None, *, run_id=None, lang=None,
              allow_loopback=False, log_stream=None, abort_event=None, webhooks=None,
              options=None, timeout_secs=None, task_name=None, allow_hosts=None):
    """Validate, create and execute a run synchronously. Returns the final record.
    timeout_secs is a shortcut for options={"timeoutSecs": ...}."""
    storage = storage or Storage()
    if timeout_secs is not None:
        options = dict(options or {}, timeoutSecs=timeout_secs)
    rec = prepare_run(actor_name, input, storage, run_id=run_id, lang=lang, options=options,
                      task_name=task_name)
    return execute_run(rec, storage, allow_loopback=allow_loopback, log_stream=log_stream,
                       abort_event=abort_event, webhooks=webhooks, allow_hosts=allow_hosts)


def stderr_stream():
    return sys.stderr
