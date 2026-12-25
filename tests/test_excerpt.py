"""As many items as fit, and no item lost because one value in it is long."""
import json
import random
import time

from ww_scraper import jsontext
from ww_scraper.excerpt import LEAST, excerpt


def size(value):
    return len(json.dumps(value, ensure_ascii=False))


def test_what_fits_stays_as_it_is():
    rows = [{"a": 1, "b": "x" * 500, "c": [1, {"d": None}], "e": {}}, {"a": "zażółć\n\"x\""}]
    assert excerpt(rows, 5000) == (rows, None) and excerpt([], 5000) == ([], None)


def test_an_item_larger_than_the_room_is_cut_not_left_out():
    items, longest = excerpt([{"url": "https://a.test/", "markdown": "word " * 50_000, "links": list(range(9000))}], 2000)
    assert items[0]["url"] == "https://a.test/" and items[0]["markdown"].startswith("word word ") and size(items) <= 2000
    assert items[0]["markdown"].endswith(" of 250,000 characters]") and items[0]["links"][-1].endswith(" of 9,000 entries]")
    assert items[0]["links"][:3] == [0, 1, 2] and longest >= LEAST


def test_long_values_give_way_before_items_do():
    rows = [{"n": n, "title": f"page {n}", "text": "word " * 2000} for n in range(100)]
    items, longest = excerpt(rows, 12_000)
    assert [i["n"] for i in items] == list(range(len(items))) and 25 <= len(items) < 40 and size(items) <= 12_000
    assert all(i["title"] == f"page {i['n']}" for i in items)               # short values are never cut
    few, more = excerpt(rows[:4], 12_000)
    assert len(few) == 4 and more > 2000 > longest


def test_no_more_items_are_read_than_needed():
    read = []

    def rows():
        for n in range(100_000):
            read.append(n)
            yield {"n": n, "text": "x" * 100}
    items, _ = excerpt(rows(), 5000)
    assert len(read) == len(items) + 1 < 60


def test_objects_of_many_fields_and_deep_values():
    items, _ = excerpt([{f"f{i}": i for i in range(5000)}], 1000)
    assert size(items) <= 1000 and items[0]["f0"] == 0 and items[0]["..."].endswith(" of 5,000 fields]")
    deep = "x"
    for _ in range(400):
        deep = [deep]
    items, _ = excerpt([{"deep": deep, "text": "y" * 5000}], 1000)
    assert "[cut: 0 of 1 entries]" in json.dumps(items)


def test_random_items_fit_and_stay_json():
    rnd = random.Random(1)

    def value(depth=0):
        r = rnd.random()
        if r < .5:
            return "".join(rnd.choices('ab "\n\\ł\x00\U0001f600', k=rnd.choice([0, 3, 30, 900, 5000])))
        if r < .7 or depth == 3:
            return rnd.choice([1, None, True, 1.5, float("nan")])
        if r < .85:
            return [value(depth + 1) for _ in range(rnd.choice([0, 2, 9]))]
        return {str(i): value(depth + 1) for i in range(rnd.choice([0, 2, 9]))}
    start = time.process_time()
    for _ in range(1500):
        rows = [{f"k{i}": value() for i in range(rnd.randint(1, 8))} for _ in range(rnd.randint(1, 8))]
        room = rnd.choice([1000, 4000, 20_000])
        items, longest = excerpt(iter(rows), room)
        assert 1 <= len(items) <= len(rows) and size(items) <= 1.1 * room, (size(items), room, len(items))
        assert longest is not None or jsontext.dumps(items) == jsontext.dumps(rows[:len(items)])
    assert time.process_time() - start < 60
