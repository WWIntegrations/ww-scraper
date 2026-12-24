"""What other programs build on stays as it is: docs/contract/ keeps the contract of every minor version, and the
code is compared with each of them. After an addition write the file of this version again:

    python -m ww_scraper contract > docs/contract/2.0.json
"""
import copy
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from ww_scraper import __version__
from ww_scraper.__main__ import main
from ww_scraper.actor import STATUSES, TERMINAL, Actor, RunAborted, RunContext, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.contract import CONTEXT, RECORDS, RUN, breaks, dumps, load, surface
from ww_scraper.schema import check

KEPT = Path(__file__).parent.parent / "docs" / "contract"
MAJOR, MINOR = __version__.split(".")[:2]


@pytest.fixture(scope="module")
def now():
    return json.loads(dumps(surface()))


# --- this version against the kept ones -------------------------------------------------------

def test_the_file_of_this_version_is_what_the_code_does(now):
    kept = load(KEPT / f"{MAJOR}.{MINOR}.json")
    assert {k for k in now if now[k] != kept.get(k)} <= {"version"} and set(kept) == set(now)


@pytest.mark.parametrize("path", sorted(KEPT.glob("*.json")), ids=lambda p: p.stem)
def test_nothing_an_earlier_version_promised_is_gone(now, path):
    """1.1 is here too: 2.0 took nothing away. What it does in another way is in docs/upgrading.md."""
    assert breaks(load(path), now) == []


def test_the_contract_is_the_same_on_every_computer(now, tmp_path):
    """Neither the directory nor the terminal nor the environment is in it, and no path of whoever made the files."""
    env = {"PYTHONPATH": str(KEPT.parent.parent), "HOME": str(tmp_path), "COLUMNS": "40", "WW_SCRAPER_LANG": "pl",
           "WW_SCRAPER_STORAGE_DIR": str(tmp_path / "s"), "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-m", "ww_scraper", "contract"], cwd=tmp_path, env=env, capture_output=True,
                          encoding="utf-8", timeout=120)
    assert json.loads(done.stdout) == now, done.stderr
    for path in KEPT.glob("*.json"):
        assert not re.search(r"(?i)/(users|home|private|tmp)/|[a-z]:\\\\", path.read_text(encoding="utf-8")), path


# --- what counts as broken --------------------------------------------------------------------

def _places(value, path=()):
    for key, part in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        if part != {}:
            yield (*path, key)
        yield from _places(part, (*path, key))


def _without(value, path):
    value = copy.deepcopy(value)
    inner = value
    for key in path[:-1]:
        inner = inner[key]
    del inner[path[-1]]
    return value


LIMITS = {"minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "pattern"}


def _may_go(part, path, any_name=False):
    """Whether it does no harm when this is taken out of a contract; None: a file without it is no contract."""
    last, before = path[-1], path[-2] if len(path) > 1 else ""
    if part == "cli":
        if last in ("arguments", "options") and len(path) == 1 or path[0] == "arguments" and len(path) == 3:
            return None
        return last in ("choices", "number", "required") if len(path) == 3 else False
    if part == "python":
        return None if last in ("name", "kind") else False if len(path) == 2 else None if any_name else False
    if before == "properties" or last == "properties":
        return False
    if path[0] in ("item", "output") or part in ("records", "run"):         # what is given
        one_of_several = before in ("enum", "type") and path[-3:-2] != ("properties",)      # a field may be named type
        return last in LIMITS or last == "default" or one_of_several
    return last in LIMITS or last in ("type", "enum", "required", "items") or before == "required"


@pytest.mark.parametrize("part", ["actors", "runOptions", "records", "mcpTools", "http", "cli", "python"])
def test_whatever_is_taken_away_is_noticed(now, part):
    seen = {True: 0, False: 0}
    for name, value in now[part].items():
        assert breaks({part: {name: value}}, {part: {}}) != []
        for path in _places(value):
            if part in ("actors", "mcpTools") and len(path) == 1:
                continue
            harmless = _may_go(part, path, any(p.get("kind") == "var keyword" for p in value) if part == "python" else False)
            if harmless is None:
                continue
            old, new = {part: {name: value}}, {part: {name: _without(value, path)}}
            assert (breaks(old, new) == []) is harmless, (name, path)
            seen[harmless] += 1
    assert seen[False] and breaks({part: now[part]}, {part: now[part]}) == []


def test_run_records_events_and_versions_stay(now):
    for path in _places(now["run"]):
        if path != ("type",):
            assert (breaks({"run": now["run"]}, {"run": _without(now["run"], path)}) == []) is _may_go("run", path), path
    for part in ("events", "context", "mcpVersions"):
        for name in now[part]:
            assert len(breaks(now, {**now, part: [x for x in now[part] if x != name]})) == 1


S, N = {"type": "string"}, {"type": "integer"}


@pytest.mark.parametrize("old, new, taken, given", [
    # as an input                                                          as an output
    (S, N, "takes no string any more", "can be integer now"),
    (S, {"type": ["string", "null"]}, "", "can be null now"),
    ({"type": "number"}, N, "takes no number any more", ""),
    (N, {"type": "number"}, "", "can be number now"),
    (S, {**S, "enum": ["a"]}, "takes only a", ""),
    ({**S, "enum": ["a"]}, {**S, "enum": ["a", "b"]}, "", "can be b now"),
    ({**S, "enum": ["a", "b"]}, {**S, "enum": ["a"]}, "takes only a", ""),
    ({**N, "maximum": 9}, {**N, "maximum": 8}, "maximum is 8, was 9", ""),
    ({**N, "maximum": 9}, {**N, "maximum": 10}, "", ""),
    ({**N, "minimum": 1}, {**N, "minimum": 2}, "minimum is 2, was 1", ""),
    ({**N, "minimum": 1}, {**N, "minimum": 0}, "", ""),
    (S, {**S, "maxLength": 5}, "maxLength is 5", ""),
    (S, {**S, "pattern": "x"}, "the pattern has changed", ""),
    ({**N, "default": 1}, {**N, "default": 2}, "the default is 2, was 1", ""),
    (N, {**N, "default": 2}, "the default is 2, was none", ""),
    ({**N, "default": None}, N, "the default is none, was null", ""),
    ({"properties": {}}, {"properties": {"a": S}}, "", ""),
    ({"properties": {}}, {"properties": {"a": S}, "required": ["a"]}, "a is required now", ""),
    ({"properties": {"a": S}}, {"properties": {"a": S}, "required": ["a"]}, "a is required now", ""),
    ({"properties": {"a": S}, "required": ["a"]}, {"properties": {"a": S}}, "", "a can be missing now"),
    ({"properties": {"a": {"items": S}}}, {"properties": {"a": {"items": N}}},
     " a[]: takes no string any more", " a[]: can be integer now"),
])
def test_a_schema_may_take_more_and_give_what_it_gave(old, new, taken, given):
    def both(part, key):
        def one(schema):
            return {part: {"x": {"input": {}, "item": {}, key: schema}}} if part == "actors" else {part: {"x": schema}}
        return breaks(one(old), one(new))
    for found, wanted in ((both("actors", "input"), taken), (both("runOptions", ""), taken),
                          (both("actors", "item"), given), (both("records", ""), given)):
        assert len(found) == bool(wanted) and all(wanted in line for line in found), (found, wanted)


def _p(name, kind="positional or keyword", **more):
    return {"name": name, "kind": kind, **more}


@pytest.mark.parametrize("old, new, wanted", [
    ([_p("a")], [_p("a"), _p("b", default="1")], ""),
    ([_p("a")], [_p("a"), _p("b")], "b is required now"),
    ([_p("a"), _p("b")], [_p("b"), _p("a")], "the order of its parameters has changed"),
    ([_p("a"), _p("b")], [_p("a"), _p("c", default="1"), _p("b")], "the order of its parameters has changed"),
    ([_p("a", default="1")], [_p("a", default="2")], "the default of a is 2, was 1"),
    ([_p("a")], [_p("a", "keyword only")], "a is keyword only now"),
    ([_p("a", "keyword only")], [_p("a")], ""),
    ([_p("a", "keyword only", default="1")], [_p("rest", "var keyword")], ""),
    ([_p("a")], [_p("b", default="1")], "a is gone"),
])
def test_a_function_can_be_called_as_before(old, new, wanted):
    found = breaks({"python": {"f": old}}, {"python": {"f": new}})
    assert found == ([f"function f: {wanted}"] if wanted else [])


@pytest.mark.parametrize("old, new, wanted", [
    ({}, {"--b": {"value": True}}, ""), ({}, {"--b": {"value": True, "required": True}}, "--b is required now"),
    ({"--a": {}}, {"--a": {"value": True}}, "--a takes a value now"),
    ({"--a": {"value": True}}, {"--a": {}}, "--a takes no value now"),
    ({"--a": {"value": True}}, {"--a": {"value": True, "number": True}}, "--a takes only numbers now"),
    ({"--a": {"value": True}}, {"--a": {"value": True, "choices": ["x"]}}, "--a takes only x"),
    ({"--a": {"value": True, "choices": ["x"]}}, {"--a": {"value": True, "choices": ["x", "y"]}}, ""),
])
def test_a_command_can_be_typed_as_before(old, new, wanted):
    def command(options, arguments=()):
        return {"cli": {"run": {"arguments": [dict(name=a, required=a.isupper()) for a in arguments], "options": options}}}
    assert breaks(command(old), command(new)) == ([f"command run: {wanted}"] if wanted else [])
    assert breaks(command({}, "A"), command({}, "Ab")) == breaks(command({}, "A"), command({}, "a")) == []
    assert len(breaks(command({}, "A"), command({}, "AB"))) == len(breaks(command({}, "a"), command({}, "A"))) == 1


# --- the records are what the contract says ---------------------------------------------------

class Steps(Actor):
    name = "test-contract"
    input_schema = {"type": "object", "properties": {"end": {"type": "string", "default": ""}, "startUrls": {"type": "array"}}}

    def run(self, ctx):
        ctx.push_data({"i": 1})
        ctx.record_failure("https://a.test/", "HTTP 500")
        end = ctx.input["end"]
        if end == "call":
            ctx.call_actor(self.name, {})
        elif end == "fail":
            raise ValueError("no")
        elif end == "wait":
            try:
                for _ in range(1000):
                    ctx.check_abort()
                    threading.Event().wait(0.01)
            except RunAborted:
                ctx.for_now()
                ctx.push_data({"i": 2})
                raise


def _wrong(schema, value):
    """Errors against the contract, and names it does not know: a field that is not in it is one that nobody promised."""
    return [*check(schema, value), *(set(value) - set(schema["properties"]) if isinstance(value, dict) else ())]


def test_run_records_are_what_the_contract_says(storage, monkeypatch, site):
    monkeypatch.setitem(ACTORS, Steps.name, Steps())
    seen, stop = {}, threading.Event()
    stop.set()
    for name, inp, more in (("ok", {}, {}), ("fail", {"end": "fail"}, {}), ("call", {"end": "call"}, {"task_name": "t"}),
                            ("late", {"end": "wait"}, {"timeout_secs": 0.1}), ("stopped", {"end": "wait"}, {"abort_event": stop}),
                            ("named", {}, {"options": {"datasetName": "all-steps"}}),
                            ("checked", {}, {"options": {"checks": {"minItems": 5}, "archive": True, "maxItems": 1}})):
        seen[name] = run_actor(Steps.name, inp, storage, **more)
    seen["again"] = run_actor(Steps.name, None, storage, run_id=seen["late"]["id"], timeout_secs=0.1)
    seen["pages"] = run_actor("website-content-crawler", {"startUrls": [site.base + "/"], "maxPages": 2, "minIntervalSecs": 0},
                              storage, allow_loopback=True, options={"purpose": "ai-train", "requireSignal": True})
    records = [*seen.values(), *storage.list_runs()]
    assert [e for rec in records for e in _wrong(RUN, rec)] == []
    assert {rec["status"] for rec in records} == set(TERMINAL) and set(RUN["properties"]["status"]["enum"]) == set(STATUSES)
    assert set().union(*records) == set(RUN["properties"])                       # each field was there once
    for key, schema in RECORDS.items():
        rows = [row for rec in storage.list_runs() for row in storage.kv(rec["id"]).get(key) or ()]
        assert rows and [e for row in rows for e in _wrong(schema["items"], row)] == [], key


def test_the_context_of_an_actor_has_what_the_contract_says(storage, monkeypatch):
    class Look(Actor):
        name = "test-look"

        def run(self, ctx):
            assert isinstance(ctx, RunContext) and all(getattr(ctx, name) is not None for name in CONTEXT)
    monkeypatch.setitem(ACTORS, Look.name, Look())
    assert run_actor(Look.name, {}, storage)["status"] == "SUCCEEDED"


# --- the command ------------------------------------------------------------------------------

def test_contract_command(tmp_path, capsys, monkeypatch, now):
    monkeypatch.setitem(ACTORS, Steps.name, Steps())                             # an actor of yours is not our promise
    assert main(["contract"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out) == now and max(map(len, out.splitlines())) < 20_000
    kept = tmp_path / "kept.json"
    kept.write_text(out, encoding="utf-8")
    assert main(["contract", "--against", str(kept)]) == 0
    assert capsys.readouterr().out == ""
    now = copy.deepcopy(now)
    now["actors"]["sitemap"]["input"]["properties"]["old"] = {"type": "string"}
    kept.write_text(json.dumps(now), encoding="utf-8")
    assert main(["contract", "--against", str(kept)]) == 1
    assert capsys.readouterr().out == "actor sitemap: input: old is gone\n"
    for text in ("{}", "[]", "no", '{"contract": 99}'):
        kept.write_text(text, encoding="utf-8")
        assert main(["contract", "--against", str(kept)]) == 2
    assert main(["contract", "--against", str(tmp_path / "none.json")]) == 2
    assert "Traceback" not in capsys.readouterr().err
