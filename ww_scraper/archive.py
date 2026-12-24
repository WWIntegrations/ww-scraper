"""Keep what a run was served, read it again without the network, and check it was not changed.

    storage/archives/<run id>/run.warc.gz     WARC 1.1 (ISO 28500), one gzip member per record
    storage/archives/<run id>/index.jsonl     where each record starts, for direct reads
    storage/archives/<run id>/manifest.json   SHA-256 of the archive and of the run's results

Off by default: the archive holds pages as they were served, so personal data in them is NOT
masked. Cookie values, pages the run's purpose rules out and `noindex` pages are not kept;
their record says so. Secret inputs are masked in addresses, headers and notes, not in pages.
An archive belongs to its run and is deleted with it, or earlier with `ww-scraper purge
--archives`. When it reaches its size limit, or the disk is almost full, the run goes on and
the archive is marked incomplete.

The manifest shows accidental or careless change. Whoever can edit the files can also write a
new manifest, so keep its root hash somewhere else when that matters.
"""
from __future__ import annotations

import copy
import datetime
import gzip
import hashlib
import json
import re
import shutil
import threading
import types
import uuid
import zlib

from requests.structures import CaseInsensitiveDict

from . import jsontext
from ._version import __version__
from .storage import Storage, StorageError, append_lines, atomic_write, inside, valid_id

WARC = "run.warc.gz"
INDEX = "index.jsonl"
MANIFEST = "manifest.json"
MAX_RECORD = 200 * 1024 * 1024
DEFAULT_MAX_MB = 1024
MIN_FREE = 500 * 1024 * 1024         # an archive never takes the last of the disk
NOT_KEPT = "archive: not in the archive of this run"
NOINDEX_NOTE = "archive: noindex, content not kept"
# keys that say when something ran, not what it found
VOLATILE = frozenset({"crawledAt"})

_REASONS = {200: "OK", 204: "No Content", 301: "Moved Permanently", 302: "Found", 303: "See Other",
            304: "Not Modified", 307: "Temporary Redirect", 308: "Permanent Redirect", 403: "Forbidden",
            404: "Not Found", 410: "Gone", 429: "Too Many Requests", 500: "Internal Server Error"}
_BREAKS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def archive_dir(storage: Storage, run_id: str):
    storage.run_path(run_id)            # refuses an id that is not a plain name
    for name in (WARC, INDEX, MANIFEST):
        inside(storage.root, "archives", run_id, name)
    return storage.root / "archives" / run_id


def _line(value) -> str:
    """One header line's worth of text: no line breaks, no control characters."""
    return _BREAKS.sub(" ", str(value)).strip()


def _masked(data, mask):
    """data with every text in it masked: a redirect target or an error can quote a secret."""
    if isinstance(data, str):
        return mask(data)
    if isinstance(data, dict):
        return {k: _masked(v, mask) for k, v in data.items()}
    return [_masked(v, mask) for v in data] if isinstance(data, list) else data


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _cookie_without_value(value: str) -> str:
    first, sep, rest = value.partition(";")
    return first.split("=", 1)[0].strip() + "=" + sep + rest


def _address(store: str, key: str) -> str:
    return f"urn:ww-scraper:{store}:{key}"


class ArchiveWriter:
    """Appends records to the run's WARC file. Safe to call from several threads."""

    def __init__(self, folder, run_id: str, mask=str, actor: str = "", max_bytes: int = None, log=None):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.run, self.mask, self.log = folder, run_id, mask, log
        self.max_bytes = max_bytes or DEFAULT_MAX_MB * 1024 * 1024
        self._lock = threading.Lock()
        self._file = types.SimpleNamespace(records=0, bytes=0, stopped="")      # stopped: why nothing more is written
        info = (f"software: ww-scraper/{__version__}\r\nformat: WARC File Format 1.1\r\n"
                f"conformsTo: https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1/\r\n"
                f"robots: obeyed\r\nisPartOf: {_line(run_id)}\r\ndescription: {_line(actor)}\r\n")
        self._write("warcinfo", None, "application/warc-fields", info.encode("utf-8"), {})

    def of(self, run_id: str) -> "ArchiveWriter":
        """This archive for a run that was called: the index says which run asked."""
        same = copy.copy(self)
        same.run = run_id
        return same

    def _write(self, kind, url, ctype, block: bytes, extra: dict, index: dict = None) -> str:
        rid = f"<urn:uuid:{uuid.uuid4()}>"
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        head = {"WARC-Type": kind, "WARC-Record-ID": rid, "WARC-Date": now}
        if url is not None:
            head["WARC-Target-URI"] = _line(url)
        head.update({k: _line(v) for k, v in extra.items() if v})
        head.update({"WARC-Block-Digest": _digest(block), "Content-Type": ctype, "Content-Length": len(block)})
        raw = ("WARC/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in head.items()) + "\r\n").encode("utf-8")
        data = gzip.compress(raw + block + b"\r\n\r\n", mtime=0)
        with self._lock:
            if self._file.stopped:
                return rid
            try:
                with open(self.folder / WARC, "ab") as fh:
                    offset = fh.tell()
                    if offset + len(data) > self.max_bytes:
                        return self._stop(rid, f"size limit of {self.max_bytes // (1024 * 1024)} MB reached")
                    if shutil.disk_usage(self.folder).free < MIN_FREE + len(data):
                        return self._stop(rid, "the disk is almost full")
                    fh.write(data)
                entry = dict({"type": kind, "url": _line(url or ""), "offset": offset, "length": len(data),
                              "date": now, "id": rid, "run": self.run}, **(index or {}))
                append_lines(self.folder / INDEX, json.dumps(entry).encode() + b"\n")
            except OSError as e:
                return self._stop(rid, f"cannot write: {e.strerror or type(e).__name__}")
            self._file.records += 1
            self._file.bytes = offset + len(data)
        return rid

    def _stop(self, rid, why: str) -> str:
        self._file.stopped = why
        if self.log is not None:
            self.log.warning(f"archive incomplete, later pages are not kept: {why}")
        return rid

    def summary(self) -> dict:
        at = self._file
        return dict({"records": at.records, "bytes": at.bytes, "complete": not at.stopped},
                    **({"reason": at.stopped} if at.stopped else {}))

    def response(self, method, url, status, headers, body, note: str = "", read: int = 0) -> str:
        """headers: [(name, value)]. body None: not kept, note says why; read: how many bytes of it had come."""
        lines = []
        for k, v in headers:
            low = k.lower()
            if low == "set-cookie":
                v = _cookie_without_value(v)
            elif low in ("content-encoding", "transfer-encoding", "content-length"):
                k = "X-Archive-Orig-" + k       # the body is stored decoded
            # bytes above 0x7f stay as they are: a header can hold UTF-8, read as latin-1
            lines.append(f"{_line(k)}: " + re.sub(r"[\x00-\x1f\x7f]+", " ", self.mask(v)) + "\r\n")
        payload = body or b""
        lines.append(f"Content-Length: {len(payload)}\r\n")
        block = (f"HTTP/1.1 {int(status)} {_REASONS.get(status, 'Status')}\r\n" + "".join(lines) + "\r\n"
                 ).encode("latin-1", "replace") + payload
        extra = {"WARC-Payload-Digest": _digest(payload)}
        if body is None:
            extra.update({"WARC-Truncated": "length" if note.startswith("too-large") else "unspecified",
                          "WW-Note": self.mask(note or "body not read")})
        return self._write("response", self.mask(url), "application/http; msgtype=response", block, extra,
                           {"method": method, "status": status, "kept": body is not None,
                            **({"note": self.mask(note), "read": read} if body is None else {"note": ""})})

    def rendered(self, url, html: bytes, refers_to: str) -> None:
        self._write("conversion", self.mask(url), "text/html; charset=utf-8", html,
                    {"WARC-Refers-To": refers_to, "WARC-Payload-Digest": _digest(html)})

    def remember(self, storage, memory: list) -> None:
        """What a run begins with besides its input, as Actor.memory() names it."""
        for store, key in memory:
            self.note(_address(store, key), "memory", {"value": storage.kv(store).get(key)})

    def note(self, url, what: str, data: dict) -> None:
        """A fact that is not a response: robots.txt as read, a refused address, a network error."""
        data = _masked(dict(data, what=what), self.mask)
        block = jsontext.encode(data, sort_keys=True)
        self._write("metadata", self.mask(url), "application/json", block, {}, {"what": what})


class ArchivedResponse:
    """What PoliteCrawler needs of a requests.Response, read from a record."""

    class _Raw:
        def __init__(self, pairs):
            self.headers = self
            self._pairs = pairs

        def items(self):
            return self._pairs

        def getlist(self, name):
            return [v for k, v in self._pairs if k.lower() == name.lower()]

    def __init__(self, status, pairs, body, note="", read=0):
        self.status_code, self.body, self.note, self.read = status, body, note, read
        self.raw = self._Raw(pairs)
        self.headers = CaseInsensitiveDict()
        for k, v in pairs:
            self.headers[k] = f"{self.headers[k]}, {v}" if k in self.headers else v

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]

    def close(self):
        pass


class ArchiveReader:
    """Answers the crawler from an archive. Nothing here opens a connection."""

    def __init__(self, folder, mask=str):
        self.folder, self.mask = folder, mask
        self._lock = threading.Lock()
        self._next: dict = {}
        self._by: dict = {}
        part = 0                         # of a run that was stopped and went on: each begins with a warcinfo record
        try:
            lines = (folder / INDEX).read_bytes().split(b"\n")
        except OSError:
            raise StorageError(f"no archive in {folder}: start the run with the archive option") from None
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue                # empty, or cut off by a crash: its page counts as not archived
            try:
                key = (e["type"], e.get("method") or e.get("what") or "", e["url"])
                numbers = e["offset"], e["length"], e["status"] if e["type"] == "response" else 0, e.get("read") or 0
                if not all(type(n) is int and 0 <= n < 1 << 60 for n in numbers):
                    raise TypeError
                part += e["type"] == "warcinfo"
                found = self._by.setdefault(key, [])
                if found and found[-1]["part"] != part:
                    # the same run asked again: what it got before it was stopped did not make it into its items
                    found[:] = [old for old in found if old.get("run") != e.get("run")]
                found.append(dict(e, part=part))
            except (KeyError, TypeError, AttributeError):
                raise StorageError(f"{INDEX} is damaged") from None

    def _entry(self, *key):
        """Records of one URL in the order they were written; the last one repeats."""
        with self._lock:
            found = self._by.get(key)
            if not found:
                return None
            i = self._next.get(key, 0)
            self._next[key] = i + 1
            return found[min(i, len(found) - 1)]

    def _block(self, entry) -> bytes:
        with open(self.folder / WARC, "rb") as fh:
            fh.seek(int(entry["offset"]))
            data = fh.read(int(entry["length"]))
        try:
            text = zlib.decompressobj(31).decompress(data, MAX_RECORD)
        except zlib.error:
            raise StorageError(f"{WARC} is damaged at {entry['offset']}") from None
        end = text.find(b"\r\n\r\n") + 4
        fields = dict(line.split(": ", 1) for line in text[:end - 4].decode("utf-8", "replace").split("\r\n")[1:] if ": " in line)
        size = fields.get("Content-Length") or ""
        block = text[end:end + int(size)] if size.isdecimal() and len(size) < 20 and end > 3 else b""
        if fields.get("WARC-Block-Digest") != _digest(block):
            raise StorageError(f"{WARC}: the record of {entry['url'][:200]} was changed")
        return block

    def response(self, method, url):
        entry = self._entry("response", method, _line(self.mask(url)))
        if entry is None:
            return None
        head, _, body = self._block(entry).partition(b"\r\n\r\n")
        pairs = []
        for line in head.decode("latin-1").split("\r\n")[1:]:
            k, _, v = line.partition(": ")
            low = k.lower()
            if low.startswith("x-archive-orig-content-length") or low == "content-length":
                continue
            pairs.append((k[len("X-Archive-Orig-"):] if low.startswith("x-archive-orig-") else k, v))
        return ArchivedResponse(int(entry["status"]), pairs, body,
                                "" if entry.get("kept") else (entry.get("note") or "body not read"), entry.get("read") or 0)

    def rendered(self, url):
        entry = self._entry("conversion", "", _line(self.mask(url)))
        return None if entry is None else self._block(entry).decode("utf-8", "replace")

    def answered(self, method, url) -> bool:
        return ("response", method, _line(self.mask(url))) in self._by

    def noted(self, url, what) -> bool:
        return ("metadata", what, _line(self.mask(url))) in self._by

    def note(self, url, what):
        entry = self._entry("metadata", what, _line(self.mask(url)))
        return None if entry is None else json.loads(self._block(entry))

    def recall(self, storage, memory: list) -> None:
        """Put into the storage of a replay what the run found in its named stores when it began."""
        for store, key in memory:
            storage.kv(store).set(key, (self.note(_address(store, key), "memory") or {}).get("value"))


# --- manifest ---------------------------------------------------------------------------------

def _hash_file(path) -> tuple:
    h, size = hashlib.sha256(), 0
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _run_ids(storage, rec) -> list:
    """The run and every run it has started, or one of those, each of them once."""
    out, waiting = {}, [rec]
    while waiting:
        rec = waiting.pop()
        if rec["id"] not in out:
            out[rec["id"]] = True
            waiting += [r for r in map(storage.load_run, reversed(rec.get("childRunIds") or [])) if r is not None]
    return list(out)


def _result_files(storage, run_id: str, runs) -> list:
    folder = archive_dir(storage, run_id)
    files = [folder / WARC, folder / INDEX]
    for rid in runs:
        for kind in ("datasets", "key_value_stores"):
            base = inside(storage.root, kind, rid)
            if base.is_dir():
                files += sorted(p for p in base.rglob("*") if p.is_file() and not p.name.endswith(".tmp"))
    return [p for p in files if p.is_file()]


def _root(manifest: dict) -> str:
    body = {k: v for k, v in manifest.items() if k != "root"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def write_manifest(storage: Storage, rec: dict) -> str:
    """Hash the archive and the results of a finished run. Returns the root hash."""
    files, runs = [], _run_ids(storage, rec)
    for p in _result_files(storage, rec["id"], runs):
        digest, size = _hash_file(p)
        files.append({"path": p.relative_to(storage.root).as_posix(), "bytes": size, "sha256": digest})
    manifest = {"manifest": 1, "runId": rec["id"], "actId": rec["actId"], "actVersion": rec.get("actVersion"),
                "software": f"ww-scraper/{__version__}", "status": rec.get("status"),
                "startedAt": rec.get("startedAt"), "finishedAt": rec.get("finishedAt"),
                "options": rec.get("options") or {}, "archive": rec.get("archive") or {}, "runs": runs, "files": files}
    manifest["root"] = _root(manifest)
    atomic_write(archive_dir(storage, rec["id"]) / MANIFEST, jsontext.encode(manifest, indent=1))
    return manifest["root"]


def verify(storage: Storage, run_id: str, root: str = None) -> dict:
    """{"ok", "root", "files", "problems"}: do the files still match the manifest (and the
    manifest the root hash you kept)?"""
    path = archive_dir(storage, run_id) / MANIFEST
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        files = manifest["files"]
        listed = {str(f["path"]): f for f in files}
    except OSError:
        raise StorageError(f"run {run_id} has no manifest: start it with the archive option") from None
    except (ValueError, KeyError, TypeError):
        return {"ok": False, "root": None, "files": 0, "problems": ["the manifest is damaged"]}
    problems = []
    actual = _root(manifest)
    if manifest.get("root") != actual:
        problems.append("the manifest was changed")
    if root and root.strip().lower() != actual:
        problems.append("the manifest is not the one with the root hash you gave")
    if manifest.get("runId") != run_id:
        problems.append("the manifest belongs to another run")
    base = storage.root.resolve()
    for name, f in listed.items():
        p = (storage.root / name).resolve()
        if base not in p.parents:
            problems.append(f"{name}: outside the storage directory")
        elif not p.is_file():
            problems.append(f"{name}: missing")
        elif _hash_file(p) != (f.get("sha256"), f.get("bytes")):
            problems.append(f"{name}: changed")
    # the manifest itself says whose files these are, so a record of the run that is gone hides nothing
    rec = storage.load_run(run_id)
    runs = [run_id, *(_run_ids(storage, rec) if rec is not None else ()), *(manifest.get("runs") or ()),
            *(name.split("/")[1] for name in listed if name.count("/") > 1 and not name.startswith("archives/"))]
    for p in _result_files(storage, run_id, [r for r in dict.fromkeys(map(str, runs)) if valid_id(r)]):
        name = p.relative_to(storage.root).as_posix()
        if name not in listed:
            problems.append(f"{name}: added after the run")
    kept = manifest.get("archive") or {}
    return {"ok": not problems, "root": actual, "files": len(listed), "problems": problems,
            "archiveComplete": bool(kept.get("complete", True))}


# --- replay -----------------------------------------------------------------------------------

def _steady(item):
    if isinstance(item, dict):
        return {k: _steady(v) for k, v in item.items() if k not in VOLATILE}
    if isinstance(item, list):
        return [_steady(v) for v in item]
    return item


def compare_items(before, after) -> dict:
    """What changed between two lists of items, ignoring when they were read."""
    def canon(i):
        return json.dumps(_steady(i), sort_keys=True, ensure_ascii=False)

    left: dict = {}
    for item in after:
        left.setdefault(canon(item), []).append(item)
    same, gone = 0, []
    for item in before:
        if left.get(canon(item)):
            left[canon(item)].pop()
            same += 1
        else:
            gone.append(item)
    new = [i for items in left.values() for i in items]
    changed = []
    by_url = {}
    for item in new:
        by_url.setdefault(str(item.get("url")), []).append(item)
    lost = []
    for item in gone:
        twin = by_url.get(str(item.get("url")))
        if item.get("url") is None or not twin:
            lost.append(item)
            continue
        other = twin.pop(0)
        a, b = _steady(item), _steady(other)
        changed.append({"url": item["url"], "fields": sorted(k for k in {**a, **b} if a.get(k) != b.get(k))})
    return {"same": same, "changed": changed, "onlyBefore": len(lost),
            "onlyAfter": sum(len(v) for v in by_url.values())}


def replay(storage: Storage, run_id: str, input_override: dict = None, *, log_stream=None) -> dict:
    """Run the same actor again on the archived pages, without the network, and compare the
    items. The new run lives in its own storage (replays/<run id>), so named datasets, saved
    recipes and monitor snapshots are not touched, and no webhook is sent."""
    from .actor import execute_run, get_actor, mask_secrets, prepare_run
    rec = storage.load_run(run_id)
    if rec is None:
        raise StorageError(f"unknown run: {run_id}")
    actor = get_actor(rec["actId"])
    if actor is None:
        raise StorageError(f"actor {rec['actId']} is not available")
    if not actor.replayable:
        raise StorageError(f"{actor.name} depends on more than the pages it read, so it cannot be replayed")
    folder = archive_dir(storage, run_id)
    reader = ArchiveReader(folder, lambda text: mask_secrets(text, ()))     # as the addresses were written
    data = storage.kv(run_id).get("INPUT", {}) or {}
    data = actor.replay_input(storage.kv(run_id), dict(data))
    data.update(input_override or {})
    options = {k: v for k, v in (rec.get("options") or {}).items() if k not in ("archive", "archiveMaxMb", "datasetName", "checks")}
    side = Storage(inside(storage.root, "replays", run_id))
    new = prepare_run(actor.name, data, side, options=options)
    new = execute_run(new, side, replay=reader, log_stream=log_stream)
    diff = compare_items(list(storage.dataset(run_id).iter_items()), list(side.dataset(new["id"]).iter_items()))
    return {"runId": run_id, "replayId": new["id"], "status": new["status"], "statusMessage": new.get("statusMessage"),
            "storage": str(side.root), "notArchived": new["stats"].get("notArchived", 0),
            "noindexPages": new["stats"].get("notKept", 0), **diff}
