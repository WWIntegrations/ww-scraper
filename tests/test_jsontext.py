"""What a run stores can be read by every JSON parser, whatever the page held."""
import csv
import io
import json
import random

import pytest

from ww_scraper import jsontext
from ww_scraper.actor import loads_strict, run_actor
from ww_scraper.extract import parse_html
from ww_scraper.storage import Storage

ODD = '{"@type": "Product", "name": "cut \\ud83d", "sku": "\\ud83d\\ude00", "gtin": NaN, "weight": 1e999, "low": -Infinity, "n": 1.5}'
CLEAN = {"@type": "Product", "name": "cut \ufffd", "sku": "\U0001f600", "gtin": None, "weight": None, "low": None, "n": 1.5}


def strict(raw):
    """Read as every other parser reads: UTF-8 and nothing that is no JSON."""
    def refuse(name):
        raise AssertionError(f"{name} in {raw[:200]!r}")
    return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw, parse_constant=refuse)


def test_json_of_a_page_is_read_as_a_browser_reads_text():
    assert jsontext.loads(ODD) == CLEAN and jsontext.loads("\ufeff" + ODD) == CLEAN
    assert jsontext.loads_at("var x = " + ODD + ";", 8) == CLEAN
    assert jsontext.loads('{"a": "one\ntwo\t"}') == {"a": "one\ntwo\t"}
    assert parse_html(f'<script type="application/ld+json">{ODD}</script>', "https://a.test/").jsonld == [CLEAN]
    for bad in ("", "{", "nope", "[1,]", "[" * 100_000, "1" * 5000):
        with pytest.raises((ValueError, RecursionError)):
            jsontext.loads(bad)


@pytest.mark.parametrize("text, want", [
    ("a\ud83d\ude00b", "a\U0001f600b"), ("\ud83d", "\ufffd"), ("\ude00\ud83d", "\ufffd\ufffd"), ("a\ud83db", "a\ufffdb"),
    ("\ud83d\ud83d\ude00", "\ufffd\U0001f600"), ("za\u017c\u00f3\u0142\u0107 \U0001f600", "za\u017c\u00f3\u0142\u0107 \U0001f600"), ("", "")])
def test_halves_of_a_pair(text, want):
    assert jsontext.whole(text) == want and jsontext.mended({text: [text]}) == {want: [want]}


def test_input_is_strict_about_numbers_and_mends_text():
    assert loads_strict('{"a": "x\\ud800"}') == {"a": "x\ufffd"} and loads_strict(b'{"a": 1}') == {"a": 1}
    for bad in ('{"a": NaN}', '{"a": 1e999}', '{"a": "one\ntwo"}'):
        with pytest.raises(ValueError):
            loads_strict(bad)


def test_whatever_is_stored_can_be_read_again(tmp_path):
    st, odd = Storage(tmp_path), {"a": "\ud800", "b": float("nan"), "c": [float("inf"), 1, "\u2028\r\n\x00"], "d": {"\udfff": 1.5}}
    clean = {"a": "\ufffd", "b": None, "c": [None, 1, "\u2028\r\n\x00"], "d": {"\ufffd": 1.5}}
    st.dataset("d1").push([odd, {"x": 1}])
    st.kv("d1").set("OUTPUT", odd)
    st.kv("d1").set("TEXT", "a\ud800")
    st.save_run({"id": "d1", "status": "SUCCEEDED", "output": odd})
    assert st.dataset("d1").items() == [clean, {"x": 1}] and st.kv("d1").get("OUTPUT") == clean and st.kv("d1").get("TEXT") == "a\ufffd"
    assert st.read_run("d1")["output"] == clean
    assert strict(st.dataset("d1").export("json")[0]) == [clean, {"x": 1}]
    assert [strict(line) for line in st.dataset("d1").export("jsonl")[0].splitlines()] == [clean, {"x": 1}]
    assert len(list(csv.reader(io.StringIO(st.dataset("d1").export("csv")[0].decode("utf-8"))))) == 3


def test_a_dataset_of_an_older_version_is_exported_as_valid_json(tmp_path):
    ds = Storage(tmp_path).dataset("d1")
    ds.push([{"a": 1}])
    with open(ds.file, "a", encoding="utf-8") as fh:
        fh.write('{"a": NaN, "b": "\\ud800"}\n')
    assert strict(ds.export("json")[0]) == [{"a": 1}, {"a": None, "b": "\ufffd"}]


def test_a_page_with_odd_product_data_is_kept(site, tmp_path):
    site.signals["/signals/odd"] = (f'<title>t</title><script type="application/ld+json">{ODD}</script>'.encode(), {}, "text/html")
    st = Storage(tmp_path)
    rec = run_actor("structured-data", {"startUrls": [site.base + "/signals/odd"], "maxPages": 1}, st, allow_loopback=True)
    assert rec["status"] == "SUCCEEDED" and rec["itemCount"] == 1, rec
    assert CLEAN in strict(st.dataset(rec["defaultDatasetId"]).export("json")[0])[0]["jsonLd"]


def test_random_values_survive():
    rnd = random.Random(3)

    def value(depth=0):
        kind = rnd.choice(["text", "text", "number", "null", "bool"] + ["list", "dict"] * (depth < 4))
        if kind == "text":
            return "".join(chr(rnd.choice([rnd.randrange(0x80), rnd.randrange(0xD000, 0xE100), rnd.randrange(0x110000)]))
                           for _ in range(rnd.randrange(6)))
        if kind == "number":
            return rnd.choice([rnd.random(), rnd.randrange(-10**20, 10**20), float("nan"), float("inf"), -0.0, 1e300])
        if kind in ("null", "bool"):
            return None if kind == "null" else rnd.random() < .5
        if kind == "list":
            return [value(depth + 1) for _ in range(rnd.randrange(4))]
        return {value(9) if rnd.random() < .5 else str(k): value(depth + 1) for k in range(rnd.randrange(4))}
    for _ in range(3000):
        got = strict(jsontext.encode(value(), default=str))
        assert strict(jsontext.encode(got)) == got == jsontext.loads(jsontext.dumps(got))
