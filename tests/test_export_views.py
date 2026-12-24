"""Export views (fields, omit, flatten, unwind, desc, clean) and the RSS format - offline."""
import csv
import io
import json
import xml.etree.ElementTree as ET

import pytest
import requests

from ww_scraper.__main__ import main
from ww_scraper.api import ScraperAPI
from ww_scraper.storage import MAX_COLUMNS, StorageError, _rss_date, apply_view, flatten_item

ITEMS = [
    {"name": "Firm A", "address": {"city": "Gdańsk", "geo": {"lat": 54.3}}, "#debug": "x",
     "emails": [{"address": "info@a.example", "role": True}, {"address": "biuro@a.example", "role": True}],
     "url": "https://a.example/", "postedAt": "2026-11-10T09:00:00Z", "description": "<b>cafe</b>"},
    {"name": "Firm B", "address": {"city": "Sopot"}, "emails": [], "tags": ["x", "y"],
     "url": "javascript:alert(1)", "date": "Tue, 10 Nov 2026 08:00:00 GMT"},
    {"#only": "hidden"},
]


@pytest.fixture
def ds(storage):
    d = storage.dataset("views")
    d.push(ITEMS)
    return d


def test_flatten_and_unwind_rules():
    assert flatten_item({"a": {"b": {"c": 1}}, "l": [1], "e": {}}) == {"a.b.c": 1, "l": [1], "e": {}}
    rows = apply_view(ITEMS[:2], unwind="emails")
    assert [r.get("address") for r in rows] == ["info@a.example", "biuro@a.example", {"city": "Sopot"}]
    assert rows[0]["name"] == "Firm A" and "emails" not in rows[2]       # empty list: item kept, field gone
    rows = apply_view(ITEMS[1:2], unwind="tags")
    assert [r["tags"] for r in rows] == ["x", "y"]
    assert apply_view(ITEMS[:1], unwind="name") == ITEMS[:1]              # not a list: unchanged


def test_fields_omit_flatten_clean_and_desc(ds):
    body, _ = ds.export("json", fields=["name", "address.city"])
    assert json.loads(body)[:2] == [{"name": "Firm A", "address.city": "Gdańsk"},
                                    {"name": "Firm B", "address.city": "Sopot"}]
    body, _ = ds.export("json", omit=["address.geo", "emails", "description"], clean=True)
    rows = json.loads(body)
    assert len(rows) == 2 and rows[0]["address"] == {"city": "Gdańsk"} and "#debug" not in rows[0]
    body, _ = ds.export("csv", flatten=True, fields=["name", "address.city", "address.geo.lat"])
    assert body.decode().splitlines() == ["name,address.city,address.geo.lat", "Firm A,Gdańsk,54.3",
                                          "Firm B,Sopot,", ",,"]
    body, _ = ds.export("json", desc=True, limit=1, clean=True)
    assert json.loads(body) == []                                         # newest item is all hidden
    body, _ = ds.export("json", desc=True, limit=2)
    assert [r.get("name") for r in json.loads(body)] == [None, "Firm B"]
    body, _ = ds.export("csv", unwind="emails", fields=["name", "address"])
    lines = body.decode().splitlines()
    assert lines[:3] == ["name,address", "Firm A,info@a.example", "Firm A,biuro@a.example"]


@pytest.mark.parametrize("written, read", [
    ("2026-11-10", "Tue, 10 Nov 2026 00:00:00 GMT"), ("2026-11-10T09:00Z", "Tue, 10 Nov 2026 09:00:00 GMT"),
    ("2026-11-10T09:00:00.1234567Z", "Tue, 10 Nov 2026 09:00:00 GMT"), ("20261110T090000z", "Tue, 10 Nov 2026 09:00:00 GMT"),
    ("2026-11-10 09:00:00 -0330", "Tue, 10 Nov 2026 12:30:00 GMT"), ("2026-11-10T09:00:00+01", "Tue, 10 Nov 2026 08:00:00 GMT"),
    ("Tue, 10 Nov 2026 09:00:00 +0100", "Tue, 10 Nov 2026 08:00:00 GMT"), (1762765200000, "Mon, 10 Nov 2025 09:00:00 GMT"),
    *((nothing, None) for nothing in ("", "yesterday", "2026-13-10", "0001-01-01T00:00:00+05:00", "2026-11-10T09:00+99:00",
                                      float("inf"), 10 ** 30, -10 ** 30, True, ["2026-11-10"]))])
def test_dates_in_a_feed_are_the_same_in_every_python(written, read):
    assert _rss_date(written) == read


def test_rss_feed(ds):
    body, ctype = ds.export("rss", clean=True)
    assert ctype.startswith("application/rss+xml")
    root = ET.fromstring(body)
    items = root.findall("./channel/item")
    assert [i.findtext("title") for i in items] == ["Firm A", "Firm B"]
    assert items[0].findtext("link") == "https://a.example/"
    assert items[0].findtext("pubDate") == "Tue, 10 Nov 2026 09:00:00 GMT"
    assert items[0].findtext("description") == "<b>cafe</b>"           # escaped in the XML, text here
    assert b"<b>" not in body
    assert items[1].find("link") is None                                  # javascript: is not a link
    assert items[1].findtext("pubDate") == "Tue, 10 Nov 2026 08:00:00 GMT"
    assert root.findtext("./channel/link") == "https://a.example/"


def test_rss_needs_a_title_or_url(storage):
    d = storage.dataset("numbers")
    d.push([{"n": 1}])
    with pytest.raises(StorageError):
        d.export("rss")


def test_cli_export_options(ds, storage, capsys):
    st = ["--storage", str(storage.root)]
    assert main(["export", "views", "--format", "csv", "--flatten", "--omit", "emails,tags",
                 "--fields", "name,address.city", "--clean", *st]) == 0
    assert capsys.readouterr().out.splitlines()[:3] == ["name,address.city", "Firm A,Gdańsk", "Firm B,Sopot"]
    assert main(["export", "views", "--format", "jsonl", "--unwind", "emails", "--fields", "address", *st]) == 0
    assert capsys.readouterr().out.count("@a.example") == 2
    assert main(["export", "views", "--format", "rss", "--desc", "--clean", *st]) == 0
    assert capsys.readouterr().out.index("Firm B") < 400
    storage.dataset("numbers").push({"n": 1})
    assert main(["export", "numbers", "--format", "rss", *st]) == 2


def test_api_export_options(ds, storage):
    api = ScraperAPI(storage, port=0, token="t")
    api.start()
    try:
        h = {"Authorization": "Bearer t"}
        r = requests.get(api.url + "/v2/datasets/views/items?format=json&flatten=1&fields=name,address.city"
                         "&clean=true&desc=1", headers=h, timeout=5)
        assert r.json() == [{"name": "Firm B", "address.city": "Sopot"}, {"name": "Firm A", "address.city": "Gdańsk"}]
        r = requests.get(api.url + "/v2/datasets/views/items?unwind=emails&omit=address,description",
                         headers=h, timeout=5)
        assert len(r.json()) == 4
        r = requests.get(api.url + "/v2/datasets/views/items?format=rss&clean=1", headers=h, timeout=5)
        assert r.headers["Content-Type"].startswith("application/rss+xml") and b"<rss" in r.content
    finally:
        api.shutdown()


# --- spreadsheets ---------------------------------------------------------------------------------

@pytest.mark.parametrize("value, cell", [
    ("=1+1", "'=1+1"), ("@SUM(A1)", "'@SUM(A1)"), ("+48 58 000 00 00", "'+48 58 000 00 00"), ("-1", "'-1"), ("\t=1", "'\t'=1"),
    ("\r=1", "'\r'=1"), ("\uff1dSUM(A1)", "'\uff1dSUM(A1)"), ("A;=HYPERLINK(0)", "A;'=HYPERLINK(0)"), ("A;-1", "A;'-1"),
    ("A\t@x", "A\t'@x"), ("A\n=1", "A\n'=1"), ("A\r\n=1", "A\r\n'=1"), ("A\n-cmd|' /C calc'!A0", "A\n'-cmd|' /C calc'!A0"),
    ("A\n+SUM(1)", "A\n'+SUM(1)"), ("A\n-Sheet1!A1", "A\n'-Sheet1!A1"),
    # what no spreadsheet takes for a formula stays as it is
    ("A\n- oak\n- pine, 20-30 cm", "A\n- oak\n- pine, 20-30 cm"), ("a = b; c", "a = b; c"), ("me@a.test", "me@a.test"),
    ("https://a.test/?a=1&b=-2", "https://a.test/?a=1&b=-2"), ("1-2", "1-2"), ("", ""),
    (-0.1276, "-0.1276"), (-5, "-5"), (1e-07, "1e-07"), (True, "true"), (None, ""), (["=1", "a;=1"], '["=1", "a;\'=1"]')])
def test_a_cell_of_a_csv_file_is_never_a_formula(storage, value, cell):
    """Also in a spreadsheet whose list separator is ";": one that opens the file with a comma as text."""
    storage.dataset("t").push([{"a": value, "b": 1}])
    rows = list(csv.reader(io.StringIO(storage.dataset("t").export("csv")[0].decode(), newline="")))
    assert rows == [["a", "b"], [cell, "1"]]
    storage.dataset("h").push([{"=cmd|' /C calc'!A0": 1, "@x": 2, "ok": 3}])
    assert storage.dataset("h").export("csv")[0].decode().splitlines()[0] == "'=cmd|' /C calc'!A0,'@x,ok"


def test_a_page_that_names_its_own_fields_does_not_blow_up_a_table(storage):
    """1,500 items with a field of their own each: a table of 1,500 x 1,500 cells, nearly all of them empty."""
    ds = storage.dataset("wide")
    ds.push([{"url": f"https://a.test/{i}", f"p{i}": i} for i in range(1500)])
    rows = list(csv.reader(io.StringIO(ds.export("csv")[0].decode())))
    assert len(rows) == 1501 and {len(r) for r in rows} == {MAX_COLUMNS + 1} and rows[0][-1] == "otherFields"
    assert rows[1][:3] == ["https://a.test/0", "0", ""] and rows[1][-1] == "" and json.loads(rows[1500][-1]) == {"p1499": 1499}
    assert len(ds.export("csv")[0]) < 2_000_000 and len(ds.export("html")[0]) < 20_000_000
    asked = ["url", "p1499"]
    assert ds.export("csv", fields=asked)[0].decode().splitlines()[1500] == "https://a.test/1499,1499"
    every = ["url", *(f"p{i}" for i in range(1500))]                        # who names them gets them
    assert len(ds.export("csv", fields=every)[0].splitlines()[0].split(b",")) == 1501
    ds = storage.dataset("taken")
    ds.push([{"otherFields": "mine", **{f"p{i}": i for i in range(1200)}}])
    head, row = csv.reader(io.StringIO(ds.export("csv")[0].decode()))
    assert row[0] == "mine" and head[-1] == "otherFields_" and json.loads(row[-1])["p1199"] == 1199
    with pytest.raises(StorageError, match="too many columns for xlsx"):
        ds.export("xlsx", fields=[f"p{i}" for i in range(16_385)])


def test_deep_data_is_not_indented_to_a_thousand_times_its_size(storage):
    deep = "end"
    for _ in range(400):
        deep = {"a": [deep]}
    plain = {"url": "https://a.test/", "price": {"amount": 1}}
    storage.dataset("t").push([plain, {"data": deep}, plain])
    body = storage.dataset("t").export("json")[0].decode()
    assert json.loads(body) == [plain, {"data": deep}, plain] and len(body) < 8000
    assert body.startswith('[\n  {\n    "url": "https://a.test/",\n    "price": {\n      "amount": 1\n    }\n  },\n'
                           '  {"data": {"a"')
    storage.dataset("p").push([plain])
    assert storage.dataset("p").export("json")[0].decode() == json.dumps([plain], indent=2)
