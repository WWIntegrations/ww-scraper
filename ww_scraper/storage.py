"""Local storage primitives, kept on disk under ./storage/
(override with WW_SCRAPER_STORAGE_DIR):

    storage/datasets/<id>/items.jsonl          Dataset (append-only JSONL)
    storage/key_value_stores/<id>/<key>        KeyValueStore record
    storage/key_value_stores/<id>/.meta/<key>.json   its content-type
    storage/request_queues/<id>/requests.jsonl RequestQueue (append-only event log)
    storage/runs/<id>.json, <id>.log           run records and logs

IDs and keys are validated, and a link that leads out of the storage root is not followed: nothing outside of it
is read, written or deleted.

Unnamed storages belong to one run and share its id. Named storages (a name that is not
shaped like a run id) are shared by every run that opens them and are never purged.
"""
from __future__ import annotations

import collections
import contextlib
import csv
import datetime
import errno
import html
import io
import json
import os
import re
import secrets
import threading
import zipfile
from collections.abc import Iterator
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape, quoteattr as _xml_attr
from urllib.parse import unquote_plus, urlunsplit

from . import jsontext, liveness
from .address import absolute, one_spelling, split

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
# at most 200 characters: the key is a file name, and with its extension (".json") and the
# temporary suffix used while writing it must stay under the usual 255-byte limit
_KEY_RE = re.compile(r"^[A-Za-z0-9!_'()-][A-Za-z0-9!_.'()-]{0,199}\Z")
_RUN_ID_RE = re.compile(r"^\d{14}-[0-9a-f]{8}\Z")
_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhdw])$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}


class StorageError(ValueError):
    pass


def default_root() -> Path:
    return Path(os.environ.get("WW_SCRAPER_STORAGE_DIR", "storage"))


def new_id() -> str:
    """Sortable, unguessable id: UTC timestamp + random suffix."""
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{ts}-{secrets.token_hex(4)}"


def valid_id(value) -> bool:
    # most disks of a Mac or a Windows computer take "...-1DC0" for "...-1dc0": the id of a run has one spelling
    return isinstance(value, str) and bool(_ID_RE.match(value)) and (value == value.lower() or not is_run_id(value.lower()))


def valid_key(value) -> bool:
    return isinstance(value, str) and bool(_KEY_RE.match(value)) and ".." not in value


def is_run_id(value) -> bool:
    """True for ids made by new_id(): those storages belong to one run."""
    return isinstance(value, str) and bool(_RUN_ID_RE.match(value))


def leads_out(root, path) -> bool:
    """Is this a link to something outside of the folder root?"""
    if not os.path.islink(path):
        return False
    base, there = os.path.realpath(root), os.path.realpath(path)
    return not (there + os.sep).startswith(base.rstrip(os.sep) + os.sep)


def inside(root, *names) -> Path:
    """The path of these names below root. Somebody else can have made a storage: a link in it that leads out of it
    is not followed, neither to read nor to write nor to delete."""
    path = Path(root)
    for name in names:
        path = path / name
        if leads_out(root, path):
            raise StorageError(f"{path} is a link that leads out of the storage directory: it is not followed")
    return path


def _remove(path: Path) -> None:
    """Delete a file or a folder. Of a link only the link goes, not what it names."""
    import shutil
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def check_name(name) -> str:
    """A storage name: a valid id that cannot be mistaken for a run id."""
    if not valid_id(name) or is_run_id(name):
        raise StorageError(f"invalid storage name: {name!r} (letters, digits, '-' and '_', "
                           "up to 64, not shaped like a run id)")
    return name


def parse_duration(text) -> float:
    """'30d', '12h', '90m', '45s', '2w' -> seconds."""
    m = _DURATION_RE.match(str(text).strip().lower())
    if not m:
        raise ValueError(f"duration {text!r}: use a number and s, m, h, d or w, e.g. 30d")
    return float(m.group(1)) * _UNITS[m.group(2)]


def _parse_time(value):
    """An ISO 8601 time as an aware datetime (UTC when it carries no offset), or None."""
    if not isinstance(value, str) or not value:
        return None
    try:            # the format run records are written in (two fraction digits, also on 3.10)
        return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
            tzinfo=datetime.timezone.utc)
    except ValueError:
        pass
    try:
        t = datetime.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if path.is_dir():
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return 0


def _check_id(value) -> str:
    if not valid_id(value):
        raise StorageError(f"invalid storage id: {value!r}")
    return value


def atomic_write(path: Path, data) -> None:
    """data: bytes, or an iterator over the parts of a large file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as fh:
            for part in data if isinstance(data, Iterator) else (data,):
                fh.write(part)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def beginning(path: Path, size: int, part: int = 1 << 20):
    """The first so many bytes of a file, part by part."""
    with open(path, "rb") as fh:
        while size > 0 and (data := fh.read(min(size, part))):
            size -= len(data)
            yield data


def append_lines(path: Path, data: bytes) -> None:
    """Add whole lines to the end of a file. A power cut or a full disk can leave a part of a line there. It
    stays as it is, a line that nobody can read, and the next one begins behind it."""
    try:
        fh = open(path, "a+b")
    except FileNotFoundError:               # the first line of a storage; asked before every line, it costs as much as the line
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+b")
    with fh:
        size = fh.seek(0, os.SEEK_END)
        if size:
            fh.seek(size - 1)
            if fh.read(1) != b"\n":
                data = b"\n" + data
        fh.write(data)


_DISK = {getattr(errno, name) for name in ("ENOSPC", "EDQUOT", "EFBIG", "EROFS", "EIO") if hasattr(errno, name)}
ANOTHER_DIR = "with --storage DIR or WW_SCRAPER_STORAGE_DIR"


def disk_error(e) -> bool:
    """Does a file or the disk refuse? Libraries have OSErrors of their own (SSLError, HTTPError, an image nobody
    can read), and those are about something else."""
    return isinstance(e, OSError) and type(e).__module__ == "builtins" and (e.filename is not None or e.errno in _DISK)


# --- Dataset ---------------------------------------------------------------------------

# A spreadsheet reads a formula where a cell begins with one of these signs. One that is set to another list separator
# than the comma of the file (";" in much of Europe) begins a cell behind every ";", tab and line break of a text, too.
# There a line that begins with "-" or "+" is a list or a number far more often, so it stays when nothing in it could be
# called: no function, no program (DDE), no other file.
_FORMULA = re.compile(r"[=@](?<![^;\t\r\n].)|[+-](?:(?<![^;\t\r].)|(?<=\n.)(?=[^\n]*?(?:\w\(|\||![A-Za-z$])))")
_FIRST = ("\t", "\r", "\uff1d", "\uff0b", "\uff0d", "\uff20")    # Japanese ones take the wide signs as well


def _csv_cell(v) -> str:
    """A value for a CSV file: nothing a website wrote becomes a formula. A number is one."""
    text = _text(v)
    if isinstance(v, (int, float)):
        return text
    text = _FORMULA.sub(r"'\g<0>", text)
    return "'" + text if text.startswith(_FIRST) else text


EXPORT_FORMATS = ("json", "jsonl", "csv", "xlsx", "xml", "html", "rss", "chunks")
# Characters XML 1.0 cannot hold at all (they are not escapable): dropped, never sent raw.
_XML_INVALID = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_XLSX_CELL_MAX = 32767          # Excel refuses longer cells
_XLSX_ROWS_MAX = 1_048_576
_XLSX_COLUMNS_MAX = 16_384
MAX_COLUMNS = 1000              # of a table whose columns nobody has named
INDENTED = 20                   # levels


def table_of(items, fields=None, most=MAX_COLUMNS) -> tuple:
    """(columns, rows) of a table: the fields asked for, or all that occur. Every row has a cell in every column, and a
    page that names its own fields can have any number of them: those after the first ones share one column, as JSON."""
    if fields:
        return list(fields), items
    cols = list(dict.fromkeys(k for it in items for k in it))
    if len(cols) <= most:
        return cols, items
    first, name = dict.fromkeys(cols[:most]), "otherFields"
    while name in first:
        name += "_"
    return [*first, name], [{**{k: v for k, v in it.items() if k in first},
                             name: {k: v for k, v in it.items() if k not in first} or None} for it in items]


def _pretty(items) -> bytes:
    """The items as JSON for people. One that is nested deeper than anybody reads stands in one line: its indents
    would be a thousand times larger than itself."""
    deep = [jsontext.deeper(it, INDENTED) for it in items]
    if not any(deep):
        return jsontext.encode(items, indent=2)
    rows = (jsontext.dumps(it, indent=None if d else 2).replace("\n", "\n  ") for it, d in zip(items, deep))
    return ("[\n  " + ",\n  ".join(rows) + "\n]").encode("utf-8")


def _text(v) -> str:
    """One cell as text: nested values as JSON, booleans lower-case, None empty."""
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _xml_text(v) -> str:
    return _xml_escape(_XML_INVALID.sub("", _text(v)))


def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _xlsx(items, cols) -> bytes:
    """A minimal SpreadsheetML workbook, standard library only. Text goes in inline-string
    cells, which Excel never evaluates, so a value starting with '=' stays text."""
    if len(items) + 1 > _XLSX_ROWS_MAX:
        raise StorageError(f"too many rows for xlsx ({len(items)}); use csv or jsonl")
    if len(cols) > _XLSX_COLUMNS_MAX:
        raise StorageError(f"too many columns for xlsx ({len(cols)}); use csv or jsonl")

    def cell(ref, v):
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float("inf"), float("-inf")):
            return f'<c r="{ref}"><v>{v!r}</v></c>'
        s = _XML_INVALID.sub("", _text(v))[:_XLSX_CELL_MAX]
        if s == "":
            return ""
        return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_xml_escape(s)}</t></is></c>'

    rows = []
    for r, values in enumerate([cols] + [[it.get(c) for c in cols] for it in items], start=1):
        cells = "".join(cell(f"{_col_letter(i)}{r}", v) for i, v in enumerate(values))
        rows.append(f'<row r="{r}">{cells}</row>')
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             f'<sheetData>{"".join(rows)}</sheetData></worksheet>')
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="items" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>'),
        "xl/worksheets/sheet1.xml": sheet,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in parts.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))  # same items, same bytes
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, body.encode("utf-8"))
    return buf.getvalue()


def _xml(items) -> bytes:
    """<items><item><field name="key">value</field>...</item></items>. Keys go in an
    attribute because a scraped key is rarely a valid element name."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<items>']
    for it in items:
        out.append("  <item>")
        for k, v in it.items():
            out.append(f"    <field name={_xml_attr(_XML_INVALID.sub('', str(k)))}>{_xml_text(v)}</field>")
        out.append("  </item>")
    out.append("</items>\n")
    return "\n".join(out).encode("utf-8")


def _html(items, cols, title: str) -> bytes:
    """A self-contained table: every value escaped, no scripts, a CSP that forbids them."""
    esc = lambda v: html.escape(_text(v), quote=True)
    head = "".join(f"<th>{esc(c)}</th>" for c in cols)
    body = "".join("<tr>" + "".join(f"<td>{esc(it.get(c))}</td>" for c in cols) + "</tr>" for it in items)
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>{esc(title)}</title><style>body{{font:14px system-ui,sans-serif;margin:24px}}"
            "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:4px 8px;text-align:left;"
            "vertical-align:top;max-width:40em;overflow-wrap:anywhere}th{background:#f2f2f2}</style></head>"
            f"<body><h1>{esc(title)}</h1><p>{len(items)} item(s)</p><table><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table></body></html>\n").encode("utf-8")


# --- export views ----------------------------------------------------------------------

def _get_path(obj, path):
    """obj["a"]["b"] for "a.b"; a key that itself contains dots wins over the path."""
    if path in obj:
        return True, obj[path]
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _omit_path(obj, path):
    if path in obj:
        return {k: v for k, v in obj.items() if k != path}
    head, _, rest = path.partition(".")
    if rest and isinstance(obj.get(head), dict):
        return dict(obj, **{head: _omit_path(obj[head], rest)})
    return obj


def flatten_item(obj, prefix="") -> dict:
    """Nested objects to dotted keys: {"a": {"b": 1}} -> {"a.b": 1}. Lists stay values."""
    out = {}
    for k, v in obj.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and v:
            out.update(flatten_item(v, key + "."))
        else:
            out[key] = v
    return out


def unwind_items(items, field):
    """One row per element of item[field]. Object elements are merged into the row,
    other elements replace the field; an object field is merged; anything else, or a
    missing field, leaves the item as it is."""
    for it in items:
        v = it.get(field)
        rest = {k: x for k, x in it.items() if k != field}
        if isinstance(v, list):
            if not v:
                yield rest
            for el in v:
                yield dict(rest, **el) if isinstance(el, dict) else dict(rest, **{field: el})
        elif isinstance(v, dict):
            yield dict(rest, **v)
        else:
            yield it


def apply_view(items, *, fields=None, omit=None, flatten=False, unwind=None, clean=False):
    """The export view: clean (no '#hidden' keys, no empty items), unwind, omit, flatten,
    then fields (dotted paths reach into objects)."""
    out = []
    for it in (unwind_items(items, unwind) if unwind else items):
        if clean:
            it = {k: v for k, v in it.items() if not str(k).startswith("#")}
            if not it:
                continue
        for path in omit or ():
            it = _omit_path(it, path)
        if flatten:
            it = flatten_item(it)
        if fields:
            picked = {}
            for f in fields:
                found, v = _get_path(it, f)
                if found:
                    picked[f] = v
            it = picked
        out.append(it)
    return out


_RSS_TITLE = ("title", "name", "headline", "organization", "url")
_RSS_LINK = ("url", "link", "applyUrl", "website", "startUrl", "osmUrl", "finalUrl")
_RSS_DATE = ("date", "postedAt", "datePublished", "published", "publishedAt", "pubDate",
             "updated", "updatedAt", "dateModified", "lastModified", "createdAt", "startDate")
_RSS_TEXT = ("description", "summary", "text", "snippet", "markdown")


_ISO_DATE = re.compile(r"(\d{4})-?(\d\d)-?(\d\d)(?:[T ](\d\d):?(\d\d)(?::?(\d\d))?(?:[.,]\d+)?)? ?(?:Z|([+-])(\d\d):?(\d\d)?)?",
                       re.A | re.I)


def _iso_date(text: str):
    """A date in ISO 8601, or None. What datetime.fromisoformat takes depends on the version of Python."""
    m = _ISO_DATE.fullmatch(text)
    if not m:
        return None
    *parts, sign, hours, minutes = m.groups()
    away = datetime.timedelta(hours=int(hours or 0), minutes=int(minutes or 0)) * (-1 if sign == "-" else 1)
    return datetime.datetime(*(int(p or 0) for p in parts), tzinfo=datetime.timezone(away))


def _rss_date(value):
    """The date as a feed writes it, or None when it is none."""
    from email.utils import format_datetime, formatdate, parsedate_to_datetime
    with contextlib.suppress(ValueError, TypeError, IndexError, OverflowError, OSError):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return formatdate(value / 1000 if value > 1e11 else value, usegmt=True)
        if isinstance(value, str):
            d = _iso_date(value.strip()) or parsedate_to_datetime(value.strip())
            if d.tzinfo is None:
                d = d.replace(tzinfo=datetime.timezone.utc)
            return format_datetime(d.astimezone(datetime.timezone.utc), usegmt=True)
    return None


def _first(it, keys):
    for k in keys:
        v = it.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _rss(items, title: str) -> bytes:
    """RSS 2.0 from items with a title-, url- or date-like field. Only http(s) values
    become links; every value is escaped; XML-invalid characters are dropped."""
    def text(v, n=None):
        s = _XML_INVALID.sub("", _text(v))
        return _xml_escape(s[:n] if n else s)

    def http(v):
        return isinstance(v, str) and v.lower().startswith(("http://", "https://"))

    entries = []
    for it in items:
        t, link = _first(it, _RSS_TITLE), _first(it, _RSS_LINK)
        link = link if http(link) else None
        if t is None and link is None:
            continue
        parts = [f"<title>{text(t if t is not None else link, 500)}</title>"]
        if link:
            parts.append(f"<link>{text(link)}</link>")
        guid = link or it.get("id")
        if guid:
            parts.append(f'<guid isPermaLink="{"true" if link else "false"}">{text(guid)}</guid>')
        when = _rss_date(_first(it, _RSS_DATE))
        if when:
            parts.append(f"<pubDate>{when}</pubDate>")
        desc = _first(it, _RSS_TEXT)
        if desc is not None:
            parts.append(f"<description>{text(desc, 2000)}</description>")
        entries.append("<item>" + "".join(parts) + "</item>")
    if items and not entries:
        raise StorageError("rss needs items with a title, name or url field")
    channel_link = next((_first(i, _RSS_LINK) for i in items if http(_first(i, _RSS_LINK))), None)
    origin = ""
    if channel_link:
        sp = split(channel_link)
        origin = f"{sp.scheme}://{sp.netloc}/"
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
            f"<title>{text(title)}</title><link>{text(origin or 'http://127.0.0.1/')}</link>"
            f"<description>{text(title)} from ww-scraper</description>"
            + "".join(entries) + "</channel></rss>\n")
    return body.encode("utf-8")


class Dataset:
    """List of JSON objects (one per line). Items are only added to it, with one exception: go_back()."""

    def __init__(self, root: Path, dataset_id: str):
        self.id = _check_id(dataset_id)
        self.path = inside(root, "datasets", self.id)
        self.file = inside(self.path, "items.jsonl")
        self._lock = threading.Lock()

    def push(self, items) -> int:
        if isinstance(items, dict):
            items = [items]
        lines = []
        for it in items:
            if not isinstance(it, dict):
                raise StorageError("dataset items must be JSON objects")
            lines.append(jsontext.encode(it, default=str) + b"\n")
        if not lines:
            return 0
        with self._lock:
            append_lines(self.file, b"".join(lines))
        return len(lines)

    def iter_items(self, offset: int = 0, limit=None):
        if not self.file.exists():
            return
        n = 0
        idx = 0
        with open(self.file, "rb") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue            # cut off by a crash, maybe in the middle of a letter
                if idx < offset:
                    idx += 1
                    continue
                idx += 1
                yield obj
                n += 1
                if limit is not None and n >= limit:
                    return

    def items(self, offset: int = 0, limit=None) -> list:
        return list(self.iter_items(offset, limit))

    def count(self) -> int:
        return sum(1 for _ in self.iter_items())

    def size(self) -> int:
        """Bytes written so far."""
        try:
            return self.file.stat().st_size
        except FileNotFoundError:
            return 0

    def go_back(self, size: int) -> None:
        """Make it again what it was when it had this size (see RunContext.for_now)."""
        with self._lock:
            if self.size() > size:
                atomic_write(self.file, beginning(self.file, size))

    def since(self, size: int):
        """The items written after the dataset had this size."""
        if self.size() <= size:
            return
        with open(self.file, "rb") as fh:
            fh.seek(size)
            for line in fh:
                with contextlib.suppress(ValueError):       # cut off by a crash
                    yield json.loads(line)

    # -- schema and views ---------------------------------------------------------------
    @property
    def schema_file(self) -> Path:
        return inside(self.path, "schema.json")

    def set_schema(self, schema: dict) -> None:
        atomic_write(self.schema_file, jsontext.encode(schema, indent=2))

    def schema(self):
        try:
            return json.loads(self.schema_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def view(self, name: str) -> dict:
        """Export options of a named view from the dataset's schema."""
        views = (self.schema() or {}).get("views") or {}
        if name not in views:
            raise StorageError(f"unknown view: {name!r}" + (f" (views: {', '.join(views)})" if views else
                                                           " (this dataset has no views)"))
        return views[name]

    def export(self, fmt: str = "json", offset: int = 0, limit=None, fields=None, *,
               omit=None, flatten=False, unwind=None, desc=False, clean=False, view=None,
               chunk_size=None, chunk_overlap=None):
        """Return (bytes, content_type) in json | jsonl | csv | xlsx | xml | html | rss | chunks.
        chunks: JSONL, one record per Markdown chunk with url, title and headingPath
        (chunk_size and chunk_overlap in characters, see ww_scraper/loaders.py);
        fields: keep only these keys (dotted paths reach into objects), in this order;
        omit: drop these keys or dotted paths; flatten: nested objects to dotted keys;
        unwind: one row per element of this list field; desc: newest first;
        clean: drop '#hidden' keys and items left empty."""
        if fmt not in EXPORT_FORMATS:
            raise StorageError(f"unsupported format: {fmt!r} ({', '.join(EXPORT_FORMATS)})")
        if view:                     # a named view supplies options not given explicitly
            v = self.view(view)
            fields = fields or v.get("fields")
            omit = omit or v.get("omit")
            flatten = flatten or bool(v.get("flatten"))
            unwind = unwind or v.get("unwind")
            desc = desc or bool(v.get("desc"))
            clean = clean or bool(v.get("clean"))
        if desc:
            items = self.items()[::-1]
            items = items[offset:offset + limit if limit is not None else None]
        else:
            items = self.items(offset, limit)
        fields = [f for f in (fields or []) if f]
        omit = [f for f in (omit or []) if f]
        if fields or omit or flatten or unwind or clean:
            items = apply_view(items, fields=fields, omit=omit, flatten=flatten,
                               unwind=unwind or None, clean=clean)
        if fmt == "rss":
            return _rss(items, f"Dataset {self.id}"), "application/rss+xml; charset=utf-8"
        if fmt == "chunks":
            from .loaders import DEFAULT_CHUNK_SIZE, DEFAULT_OVERLAP, chunk_items
            try:
                rows = chunk_items(items, chunk_size or DEFAULT_CHUNK_SIZE,
                                   DEFAULT_OVERLAP if chunk_overlap is None else chunk_overlap)
                body = "".join(jsontext.dumps(c) + "\n" for c in rows)
            except ValueError as e:
                raise StorageError(str(e)) from None
            return body.encode("utf-8"), "application/jsonl; charset=utf-8"
        if fmt == "json":
            return _pretty(items), "application/json; charset=utf-8"
        if fmt == "jsonl":
            body = "".join(jsontext.dumps(i) + "\n" for i in items)
            return body.encode("utf-8"), "application/jsonl; charset=utf-8"
        if fmt == "xml":
            return _xml(items), "application/xml; charset=utf-8"
        cols, items = table_of(items, fields)
        if fmt == "xlsx":
            return _xlsx(items, cols), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if fmt == "html":
            return _html(items, cols, f"Dataset {self.id}"), "text/html; charset=utf-8"
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow([_csv_cell(c) for c in cols])
            for it in items:
                w.writerow([_csv_cell(it.get(c)) for c in cols])
            return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8"
        raise StorageError(f"unsupported format: {fmt!r}")


# --- KeyValueStore ---------------------------------------------------------------------

# a media type with its parameters: a storage somebody else has made must not write headers into an answer of the API
_MEDIA_TYPE = re.compile(r"[\w!#$&^.+-]+/[\w!#$&^.+-]+(?: *; *[\w!#$&^.+-]+=(?:[\w!#$&^.+-]+|\"[ !#-\[\]-~]*\"))*", re.A)


class KeyValueStore:
    """Named records stored as files, each with its content-type."""

    def __init__(self, root: Path, store_id: str):
        self.id = _check_id(store_id)
        self.path = inside(root, "key_value_stores", self.id)

    def _paths(self, key):
        if not valid_key(key):
            raise StorageError(f"invalid key: {key!r}")
        return inside(self.path, key), inside(self.path, ".meta", f"{key}.json")

    def set(self, key: str, value, content_type: str = None) -> None:
        data_path, meta_path = self._paths(key)
        if isinstance(value, bytes):
            data, ctype = value, content_type or "application/octet-stream"
        elif isinstance(value, str):
            data, ctype = jsontext.whole(value).encode("utf-8"), content_type or "text/plain; charset=utf-8"
        else:
            data = jsontext.encode(value, indent=2, default=str)
            ctype = content_type or "application/json; charset=utf-8"
        # the type first: a process killed between the two leaves no record that nobody knows how to read
        atomic_write(meta_path, json.dumps({"contentType": ctype, "size": len(data)}).encode())
        atomic_write(data_path, data)

    def _content_type(self, meta_path: Path) -> str:
        with contextlib.suppress(OSError, ValueError, LookupError, TypeError):
            kind = json.loads(meta_path.read_text(encoding="utf-8"))["contentType"]
            if _MEDIA_TYPE.fullmatch(kind):
                return kind
        return "application/octet-stream"

    def get_record(self, key: str):
        """(bytes, content_type) or None."""
        data_path, meta_path = self._paths(key)
        if not data_path.is_file():
            return None
        return data_path.read_bytes(), self._content_type(meta_path)

    def about(self, key: str) -> dict:
        """Key, content type and size of a record, without reading it."""
        data_path, meta_path = self._paths(key)
        return {"key": key, "contentType": self._content_type(meta_path), "bytes": data_path.stat().st_size}

    def get(self, key: str, default=None):
        rec = self.get_record(key)
        if rec is None:
            return default
        data, ctype = rec
        if ctype.startswith("application/json"):
            return json.loads(data.decode("utf-8"))
        if ctype.startswith("text/"):
            return data.decode("utf-8", "replace")
        return data

    def update(self, key: str, change):
        """Read a record and write what change(value) makes of it (value is None when there is none), while no
        other run does the same. Returns the new value."""
        self._paths(key)
        inside(self.path, ".lock")
        with liveness.alone(self.path):
            value = change(self.get(key))
            self.set(key, value)
        return value

    def set_schema(self, schema: dict) -> None:
        atomic_write(inside(self.path, ".schema.json"), jsontext.encode(schema, indent=2))

    def schema(self):
        try:
            return json.loads(inside(self.path, ".schema.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def keys(self, collection: str = None) -> list:
        """Record keys; with collection, only those the store's schema puts in it."""
        if collection is not None:
            from .schema import collection_for
            schema = self.schema() or {}
            if collection not in (schema.get("collections") or {}):
                raise StorageError(f"unknown collection: {collection!r}")
            return [k for k in self.keys() if collection_for(schema, k)[0] == collection]
        if not self.path.is_dir():
            return []
        return sorted(p.name for p in self.path.iterdir()
                      if p.is_file() and valid_key(p.name) and not leads_out(self.path, p))

    def delete(self, key: str) -> None:
        for p in self._paths(key):
            if p.exists():
                p.unlink()


# --- RequestQueue ----------------------------------------------------------------------

# Parameters that only say where a click came from: the page is the same without them.
TRACKING_PARAMS = frozenset({
    "gclid", "gclsrc", "dclid", "gbraid", "wbraid", "fbclid", "msclkid", "yclid", "ttclid",
    "twclid", "li_fat_id", "igshid", "srsltid", "mc_cid", "mc_eid", "_hsenc", "_hsmi",
    "mkt_tok", "_ga", "_gl", "pk_campaign", "pk_kwd", "pk_source", "pk_medium",
})
TRACKING_PREFIXES = ("utm_", "mtm_")


def _param_name(part: str) -> str:
    return unquote_plus(part.split("=", 1)[0]).lower()


def is_tracking_param(name: str) -> bool:
    name = name.lower()
    return name in TRACKING_PARAMS or name.startswith(TRACKING_PREFIXES)


def normalize_query(query: str) -> str:
    """Tracking parameters dropped, the rest sorted by name. Values keep their original
    encoding, and repeated names keep their relative order (a=1&a=2 is not a=2&a=1)."""
    parts = [p for p in query.split("&") if p and not is_tracking_param(_param_name(p))]
    return "&".join(sorted(parts, key=_param_name))


def normalize_url(url: str) -> str:
    """Default unique_key: lowercase scheme/host, no fragment, no default port, '/' path,
    query parameters sorted and tracking parameters (utm_*, gclid, fbclid, ...) removed.
    The trailing slash is kept: /a and /a/ can be different pages (the crawler learns
    per site from rel=canonical when they are not, see ww_scraper/dedupe.py). An address
    that cannot be read is its own key."""
    url = absolute("", url)
    p = split(url)
    host = p.netloc.rpartition("@")[2]
    if not host:
        return url
    return urlunsplit((p.scheme, host, one_spelling(p.path) or "/", normalize_query(one_spelling(p.query)), ""))


# a hostile journal cannot make a resumed crawl replay without end
MAX_QUEUE_PAGES = 1_000_000

class _QueueBase:
    """Shared queue logic; subclasses decide whether events are persisted."""

    def __init__(self):
        self._requests: dict = {}
        self._handled: set = set()
        self._pending: collections.deque = collections.deque()
        self._in_progress: set = set()
        self._again: dict = {}          # failed for a reason that may pass, in order
        # what the duplicate guard registered of each page (DuplicateGuard.register), in order; a
        # resumed crawl replays them, so pages it already has stay known. Only a durable queue
        # keeps them: an in-memory one is never resumed.
        self.pages: list = []
        self.duplicates = 0             # handled requests that led to a page the crawl had already
        self.repeats = 0                # those of them that were sent
        # what a run wrote down with each request it finished, and with each value of a list it works
        # through (RunContext.pending); of the last one also how large its dataset was then
        self.marks: dict = {}
        self.done: dict = {}
        self.stored = None
        self._keep_pages = False
        self._lock = threading.Lock()

    def _log(self, event: dict) -> None:  # pragma: no cover - overridden
        pass

    def _apply(self, ev: dict) -> None:
        op, key = ev.get("op"), ev.get("unique_key")
        if not key:
            return
        if op == "add" and key not in self._requests:
            self._requests[key] = {k: ev.get(k) for k in ("unique_key", "url", "depth", "user_data")}
            if ev.get("forefront"):
                self._pending.appendleft(key)
            else:
                self._pending.append(key)
        elif op == "again" and key in self._handled:
            self._handled.discard(key)
            self._requests[key].pop("error", None)
            self._again.pop(key, None)
            self.marks.pop(key, None)
            self._pending.append(key)
        elif op == "done":
            self.done[key] = dict(self._kept(ev), again=bool(ev.get("again")))
        elif op in ("handled", "failed") and key in self._requests:
            self._handled.add(key)
            if ev.get("error"):
                self._requests[key]["error"] = ev["error"]
            if ev.get("again"):
                self._again[key] = True
            kept = self._kept(ev)
            if kept:
                self.marks[key] = kept
            duplicate = ev.get("duplicate")
            self.duplicates += bool(duplicate)
            self.repeats += duplicate == "sent"
            page = ev.get("page")
            if (self._keep_pages and isinstance(page, list) and len(page) in (3, 4, 5) and all(isinstance(x, str) for x in page)
                    and len(self.pages) < MAX_QUEUE_PAGES):
                self.pages.append(tuple(page))
            first = ev.get("first")
            if isinstance(first, str) and first in self._requests:
                self._pending.appendleft(first)         # fetch_next() passes over its old place, and what is done

    def _kept(self, ev: dict) -> dict:
        kept = ev.get("run")
        if not isinstance(kept, dict):
            return {}
        if isinstance(kept.get("stored"), int):
            self.stored = kept["stored"]
        return {k: v for k, v in kept.items() if k != "stored"}

    def _add_event(self, url, unique_key, depth, user_data, forefront):
        ev = {"op": "add", "unique_key": unique_key or normalize_url(url), "url": url,
              "depth": int(depth), "user_data": user_data or {}}
        if forefront:
            ev["forefront"] = True
        return ev

    def add(self, url: str, unique_key: str = None, depth: int = 0, user_data=None,
            forefront: bool = False) -> bool:
        """Add a request unless its unique_key is known. forefront=True puts it at the head
        of the queue (handled next) instead of the tail."""
        ev = self._add_event(url, unique_key, depth, user_data, forefront)
        with self._lock:
            if ev["unique_key"] in self._requests:
                return False
            self._log(ev)
            self._apply(ev)
            return True

    def add_many(self, requests, forefront: bool = False) -> list:
        """Add several requests (URLs or dicts with url, unique_key, depth, user_data) in one
        journal write. Returns one bool per request: True when it was new. With forefront,
        the batch goes to the head of the queue in the order given."""
        evs = self._add_events(requests, forefront)
        with self._lock:
            new = self._unknown(evs)
            if forefront:
                new.reverse()            # appendleft one by one keeps the given order
            self._record(new)
        added = {id(ev) for ev in new}
        return [id(ev) in added for ev in evs]

    def waits(self, url: str) -> bool:
        """Whether this address is in the queue and not handled yet."""
        key = normalize_url(url)
        with self._lock:
            return key in self._requests and key not in self._handled

    def _add_events(self, requests, forefront: bool = False) -> list:
        rs = [{"url": r} if isinstance(r, str) else r for r in requests]
        return [self._add_event(r["url"], r.get("unique_key"), r.get("depth", 0), r.get("user_data"), forefront) for r in rs]

    def _unknown(self, events) -> list:
        new: dict = {}
        for ev in events:
            if ev["unique_key"] not in self._requests:
                new.setdefault(ev["unique_key"], ev)
        return list(new.values())

    def _record(self, events) -> None:
        if events:
            self._log_many(events)
            for ev in events:
                self._apply(ev)

    def _log_many(self, events) -> None:
        for ev in events:
            self._log(ev)

    def fetch_next(self):
        with self._lock:
            while self._pending:
                key = self._pending.popleft()
                if key in self._handled or key in self._in_progress:
                    continue
                self._in_progress.add(key)
                return dict(self._requests[key])
            return None

    def ask_again(self) -> list:
        """Put the requests back that failed for a reason that may pass (see mark_handled), behind those that
        still wait. Returns what was written down with each of them."""
        with self._lock:
            keys = list(self._again)
            kept = [self.marks.get(k, {}) for k in keys]
            self._record([{"op": "again", "unique_key": k} for k in keys])
            return kept

    def mark_handled(self, request: dict, error: str = "", page=None, *, links=(), duplicate: str = "",
                     again: bool = False, kept: dict = None, first: str = "") -> None:
        """page: what the duplicate guard registered for this request (DuplicateGuard.register);
        written in the same journal line, so a crash cannot split the two.
        links: requests found on the page, as for add_many. They are written with it and before it: a
        page counts as handled only when what it leads to is in the queue.
        duplicate: it led to a page the crawl had already, "known" before it was sent or only when it was "sent".
        again: the error may pass (a server that was down), so a resumed run asks again.
        kept: what the run writes down with it (see RunRequestQueue), in the same line as well.
        first: the address, of those that wait, that is to come next; in the same line, too."""
        key = request["unique_key"]
        ev = {"op": "failed" if error else "handled", "unique_key": key}
        if error:
            ev["error"] = str(error)[:500]
        if page is not None:
            ev["page"] = [str(x or "") for x in page]
        if duplicate:
            ev["duplicate"] = duplicate
        if error and again:
            ev["again"] = True
        if kept:
            ev["run"] = kept
        if first:
            ev["first"] = normalize_url(first)
        new = self._add_events(links)
        with self._lock:
            self._record(self._unknown(new) + [ev])
            self._in_progress.discard(key)

    def mark_done(self, value: str, *, again: bool = False, kept: dict = None) -> None:
        """A value of a list is finished; it is no request, and no crawl will see it.
        again, kept: as for mark_handled."""
        ev = {"op": "done", "unique_key": value}
        if again:
            ev["again"] = True
        if kept:
            ev["run"] = kept
        with self._lock:
            self._record([ev])

    def reclaim(self, request: dict) -> None:
        key = request["unique_key"]
        with self._lock:
            self._in_progress.discard(key)
            if key not in self._handled:
                self._pending.appendleft(key)

    @property
    def handled_count(self) -> int:
        return len(self._handled)

    @property
    def pending_count(self) -> int:
        return len(self._requests) - len(self._handled)

    @property
    def total_count(self) -> int:
        return len(self._requests)

    def is_finished(self) -> bool:
        return self.pending_count == 0

    def list_requests(self, offset: int = 0, limit: int = 100) -> list:
        """Requests in the order they were added, each with handled and error."""
        with self._lock:
            keys = list(self._requests)[offset:offset + limit]
            return [dict(self._requests[k], handled=k in self._handled) for k in keys]

    def head(self, limit: int = 10) -> list:
        """The next pending requests, without taking them."""
        with self._lock:
            out = []
            for k in self._pending:
                if k in self._handled or k in self._in_progress or any(r["unique_key"] == k for r in out):
                    continue
                out.append(dict(self._requests[k]))
                if len(out) >= limit:
                    break
            return out


class RequestQueue(_QueueBase):
    """Durable queue: every add/handled event is appended to a JSONL log and replayed on
    open, so an interrupted run resumes where it stopped. Dedup is by unique_key.
    Requests that were in progress when a run died are simply pending again."""

    def __init__(self, root: Path, queue_id: str):
        super().__init__()
        self._keep_pages = True
        self.id = _check_id(queue_id)
        self.path = inside(root, "request_queues", self.id)
        self.file = inside(self.path, "requests.jsonl")
        # how large the dataset of the run was when it began to work for now (see RunContext.for_now); what it wrote
        # down here since then does not count
        self.for_now = None
        if self.file.exists():
            with open(self.file, "rb") as fh:
                for line in fh:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue        # cut off by a crash
                    if ev.get("op") in ("for now", "goes on"):
                        self.for_now = ev.get("size")
                    elif self.for_now is None:
                        self._apply(ev)

    def begin_for_now(self, size: int) -> None:
        with self._lock:
            if self.for_now is None:
                self._log({"op": "for now", "size": size})
                self.for_now = size

    def go_on(self) -> None:
        with self._lock:
            if self.for_now is not None:
                self._log({"op": "goes on"})
                self.for_now = None

    def _log(self, event: dict) -> None:
        self._log_many([event])

    def _log_many(self, events) -> None:
        append_lines(self.file, b"".join(jsontext.encode(e) + b"\n" for e in events))


class MemoryRequestQueue(_QueueBase):
    """Same API, in memory only (standalone crawler use)."""

    def __init__(self):
        super().__init__()
        self.id = "memory"


# --- run statistics --------------------------------------------------------------------

def run_stats(runs, days: int = 30, last: int = 200, now=None) -> dict:
    """Runs started per day and status over the last `days` days (oldest first, every day
    present), and metrics of the `last` most recent runs."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    first = (now - datetime.timedelta(days=days - 1)).date()
    per_day = {(first + datetime.timedelta(days=i)).isoformat(): {} for i in range(days)}
    for r in runs:
        when = _parse_time(r.get("startedAt")) or _parse_time(r.get("createdAt"))
        if when is None:
            continue
        day = when.date().isoformat()
        if day in per_day:
            st = r.get("status") or "UNKNOWN"
            per_day[day][st] = per_day[day].get(st, 0) + 1
    recent = sorted(runs, key=lambda r: r.get("createdAt") or "", reverse=True)[:last]
    metrics = [{"id": r.get("id"), "actId": r.get("actId"), "status": r.get("status"),
                "startedAt": r.get("startedAt"), "itemCount": r.get("itemCount", 0),
                "durationMillis": (r.get("stats") or {}).get("durationMillis"),
                "requests": (r.get("stats") or {}).get("requests"),
                "failed": (r.get("stats") or {}).get("failed")} for r in recent]
    totals: dict = {}
    for counts in per_day.values():
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v
    return {"days": [dict(date=d, **c) for d, c in per_day.items()], "totals": totals, "recent": metrics}


# --- Storage root ----------------------------------------------------------------------

_MAYBE = type(None)
# what is read of the record of any run, whoever has written it
_RECORD = {"status": str, "actId": (str, _MAYBE), "statusMessage": (str, _MAYBE), "createdAt": (str, _MAYBE),
           "startedAt": (str, _MAYBE), "finishedAt": (str, _MAYBE), "itemCount": (int, _MAYBE), "stats": (dict, _MAYBE),
           "options": (dict, _MAYBE), "childRunIds": (list, _MAYBE), "archive": (dict, _MAYBE), "appended": (dict, _MAYBE)}


class Storage:
    def __init__(self, root=None):
        self.root = Path(root) if root else default_root()

    def refused(self, e: Exception) -> str:
        """Why this directory cannot be used, or "" when the error is about something else."""
        if not disk_error(e):
            return ""
        root = self.root.absolute()
        if isinstance(e.filename, (str, os.PathLike)):
            path = Path(e.filename).absolute()
            if not (path.is_relative_to(root) or root.is_relative_to(path)):
                return ""
        return e.strerror or type(e).__name__

    def refusal(self, e: Exception) -> str:
        """The same in one sentence, for whoever can name another directory."""
        why = self.refused(e)
        return f"cannot use the storage directory {self.root.absolute()}: {why}. Name another one {ANOTHER_DIR}" if why else ""

    def dataset(self, dataset_id: str) -> Dataset:
        return Dataset(self.root, dataset_id)

    def kv(self, store_id: str) -> KeyValueStore:
        return KeyValueStore(self.root, store_id)

    def queue(self, queue_id: str) -> RequestQueue:
        return RequestQueue(self.root, queue_id)

    @property
    def runs_dir(self) -> Path:
        return self.root / "runs"

    def run_path(self, run_id: str) -> Path:
        return inside(self.root, "runs", f"{_check_id(run_id)}.json")

    def log_path(self, run_id: str) -> Path:
        return inside(self.root, "runs", f"{_check_id(run_id)}.log")

    def lock_path(self, run_id: str) -> Path:
        return inside(self.root, "runs", f"{_check_id(run_id)}.lock")

    def save_run(self, record: dict) -> None:
        atomic_write(self.run_path(record["id"]), jsontext.encode(record, indent=2))

    def read_run(self, run_id: str):
        """The record as it was last written, or None. A file counts as the record of the run its name says, or
        not at all: whoever could write there must not speak for another run, nor break a list of them all."""
        if not valid_id(run_id):
            return None
        p = self.run_path(run_id)
        if not p.is_file():
            return None
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            raise StorageError(f"{p} is damaged: it holds no record of a run") from None
        if not isinstance(rec, dict) or rec.get("id") != run_id:
            return None
        return rec if all(isinstance(rec.get(k), kinds) for k, kinds in _RECORD.items()) else None

    def load_run(self, run_id: str):
        """The record of a run, or None. A run whose process is gone is settled as ABORTED."""
        rec = self.read_run(run_id)
        return liveness.settle(self, rec) if rec is not None else None

    def list_runs(self) -> list:
        """The records of all runs, oldest first."""
        if not self.runs_dir.is_dir():
            return []
        out = []
        for p in sorted(self.runs_dir.glob("*.json")):
            with contextlib.suppress(StorageError):     # damaged, or a link out of the storage
                out.append(self.load_run(p.stem))
        return [rec for rec in out if rec is not None]

    # -- named storages ---------------------------------------------------------------
    def find_dataset(self, name: str):
        """The dataset of a run or a named one, or None: a name with a typo must not read as an empty dataset."""
        if not valid_id(name) or not (self.root / "datasets" / name).is_dir() and self.load_run(name) is None:
            return None
        return self.dataset(name)                   # empty when the run has stored nothing

    def named_dataset(self, name: str) -> Dataset:
        return Dataset(self.root, check_name(name))

    def named_kv(self, name: str) -> KeyValueStore:
        return KeyValueStore(self.root, check_name(name))

    def named_queue(self, name: str) -> RequestQueue:
        return RequestQueue(self.root, check_name(name))

    # -- listing and deleting ------------------------------------------------------------
    KINDS = {"datasets": "datasets", "key-value-stores": "key_value_stores",
             "request-queues": "request_queues"}

    def _kind_dir(self, kind: str) -> Path:
        if kind not in self.KINDS:
            raise StorageError(f"unknown storage kind: {kind!r}")
        return inside(self.root, self.KINDS[kind])

    def _one_of(self, kind: str, storage_id: str) -> Path:
        return inside(self.root, self._kind_dir(kind).name, _check_id(storage_id))

    def storage_info(self, kind: str, storage_id: str):
        """{id, name, runId, kind, modifiedAt, bytes, ...counts} or None when it does not exist."""
        path = self._one_of(kind, storage_id)
        if not path.is_dir():
            return None
        files = [p for p in path.rglob("*") if p.is_file()]
        mtime = max((p.stat().st_mtime for p in files), default=path.stat().st_mtime)
        info = {"id": storage_id, "kind": kind, "name": None if is_run_id(storage_id) else storage_id,
                "runId": storage_id if is_run_id(storage_id) else None,
                "modifiedAt": datetime.datetime.fromtimestamp(mtime, datetime.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z",
                "bytes": sum(p.stat().st_size for p in files)}
        if kind == "datasets":
            ds = self.dataset(storage_id)
            info["itemCount"] = ds.count()
            info["schema"] = ds.schema()
        elif kind == "key-value-stores":
            kv = self.kv(storage_id)
            info["keyCount"] = len(kv.keys())
            info["schema"] = kv.schema()
        else:
            q = self.queue(storage_id)
            info.update(totalRequestCount=q.total_count, handledRequestCount=q.handled_count,
                        pendingRequestCount=q.pending_count)
        return info

    def list_storages(self, kind: str, named=None) -> list:
        """Info of every storage of a kind, newest first; named=True/False filters."""
        folder = self._kind_dir(kind)
        if not folder.is_dir():
            return []
        out = []
        for p in folder.iterdir():
            if not p.is_dir() or not valid_id(p.name) or leads_out(self.root, p):
                continue
            if named is not None and named == is_run_id(p.name):
                continue
            info = self.storage_info(kind, p.name)
            if info:
                out.append(info)
        return sorted(out, key=lambda i: i["modifiedAt"], reverse=True)

    def run_is_live(self, run_id: str) -> bool:
        from .actor import TERMINAL
        rec = self.load_run(run_id) if is_run_id(run_id) else None
        return rec is not None and rec.get("status") not in TERMINAL

    def delete_storage(self, kind: str, storage_id: str) -> bool:
        """Delete one storage. A storage of a run that is still going is refused."""
        path = self._one_of(kind, storage_id)
        if self.run_is_live(storage_id):
            raise StorageError(f"run {storage_id} is still going; abort it first")
        if not path.is_dir():
            return False
        _remove(path)
        return True

    def delete_run(self, run_id: str) -> bool:
        """Delete a finished run with its record, log, report and unnamed storages."""
        # only ids made by new_id() are runs: a named storage ("leads") must never be
        # removed through this path, even if a run record of that name were planted
        if not is_run_id(run_id) or self.load_run(run_id) is None:
            return False
        if self.run_is_live(run_id):
            raise StorageError(f"run {run_id} is still going; abort it first")
        for p in self.run_paths(run_id):
            _remove(p)
        return True

    # -- retention --------------------------------------------------------------------
    def run_paths(self, run_id: str) -> list:
        """Everything that belongs to one run: archive, unnamed storages, report, log, record."""
        _check_id(run_id)
        # storages first, the record last: a purge cut short leaves a record to retry with
        kinds = ("archives", "replays", "datasets", "key_value_stores", "request_queues")
        return [*(inside(self.root, kind, run_id) for kind in kinds), inside(self.root, "reports", f"{run_id}.html"),
                self.log_path(run_id), self.lock_path(run_id), self.run_path(run_id)]

    def purge(self, older_than_secs: float, dry_run: bool = False, now=None, archives_only: bool = False) -> list:
        """Delete finished runs older than older_than_secs together with their unnamed storages.
        archives_only: only their archived pages and replays, the results stay. Named storages
        and runs still going are never touched. Returns one entry per run:
        {runId, actId, status, finishedAt, bytes, paths}."""
        from .actor import TERMINAL
        now = now or datetime.datetime.now(datetime.timezone.utc)
        cutoff = now - datetime.timedelta(seconds=float(older_than_secs))
        out = []
        for rec in self.list_runs():
            rid = rec.get("id")
            if not is_run_id(rid) or rec.get("status") not in TERMINAL:
                continue
            when = _parse_time(rec.get("finishedAt")) or _parse_time(rec.get("createdAt"))
            if when is None or when > cutoff:
                continue
            paths = [p for p in self.run_paths(rid) if p.exists()
                     and (not archives_only or p.parent.name in ("archives", "replays"))]
            if archives_only and not paths:
                continue
            entry = {"runId": rid, "actId": rec.get("actId"), "status": rec.get("status"),
                     "finishedAt": rec.get("finishedAt"), "bytes": sum(_size(p) for p in paths),
                     "paths": [str(p) for p in paths]}
            out.append(entry)
        # all of them were looked at first: a link out of the storage stops this before anything is gone
        for path in (p for entry in out for p in entry["paths"]) if not dry_run else ():
            _remove(Path(path))
        return out
