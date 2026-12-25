"""What callers can rely on, as data: inputs and items of every actor, run options and run records,
MCP tools, the HTTP API, the command line and the Python functions.

    from ww_scraper.contract import breaks, surface

    ww-scraper contract > pinned.json               before an upgrade
    ww-scraper contract --against pinned.json       after it: what of that does not hold any more

Within one major version nothing in the contract is taken away or narrowed, and no default changes.
docs/contract/ keeps the contract of every minor version, and a test compares each of them with
the code: breaks(kept, surface()) must be []. New fields, options, actors and tools may come at any
time, so read what you know and ignore the rest.

Not part of it: the wording of messages and logs, the text of descriptions, the counters in `stats`,
the summary an actor writes to OUTPUT, and what an extraction finds on a page.
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import json
import re

from . import __version__
from .actor import STATUSES

FORMAT = 1
_TEXT, _TEXT_OR_NULL = {"type": "string"}, {"type": ["string", "null"]}
RUN = {"type": "object",
       "required": ["id", "actId", "status", "createdAt", "startedAt", "finishedAt", "statusMessage", "options", "actVersion",
                    "defaultDatasetId", "defaultKeyValueStoreId", "defaultRequestQueueId", "stats", "itemCount"],
       "properties": {
           **dict.fromkeys(("id", "actId", "createdAt", "statusMessage", "actVersion", "defaultDatasetId",
                            "defaultKeyValueStoreId", "defaultRequestQueueId"), _TEXT),
           "status": {"type": "string", "enum": list(STATUSES)},
           **dict.fromkeys(("startedAt", "finishedAt", "resumedFrom", "taskName"), _TEXT_OR_NULL),
           "options": {"type": ["object", "null"]}, "stats": {"type": "object"}, "itemCount": {"type": "integer"},
           "itemsForNow": {"type": "integer"},
           "output": {"type": ["object", "null"]}, "checks": {"type": "object"}, "archive": {"type": "object"},
           "parentRunId": _TEXT, "childRunIds": {"type": "array", "items": _TEXT},
           "appended": {"type": "object", "properties": {"datasetName": _TEXT, "items": {"type": "integer"}}}}}
# what a run writes to its key-value store about pages it did not take
_PAGE = {"type": "object", "required": ["url", "reason"], "properties": {"url": _TEXT, "reason": _TEXT}}
RECORDS = {"FAILED_REQUESTS": {"type": "array", "items": _PAGE},
           "EXCLUDED": {"type": "array", "items": {**_PAGE, "properties": {**_PAGE["properties"], "usage": {"type": "object"}}}}}
# what programs and actors of your own call; a name with a dot after the module is a method
PYTHON = {
    "ww_scraper": ("search",),
    "ww_scraper.actor": ("run_actor", "prepare_run", "execute_run", "Actor.run", "Actor.describe",
                         "RunContext.push_data", "RunContext.set_value", "RunContext.check_abort",
                         "RunContext.record_failure", "RunContext.set_status_message",
                         "RunContext.use_state", "RunContext.crawler", "RunContext.call_actor", "RunContext.redact_text",
                         "RunContext.pending", "RunContext.note", "RunContext.notes",
                         "RunContext.counts", "RunContext.first_time", "RunContext.for_now"),
    "ww_scraper.crawler": ("PoliteCrawler.crawl", "PoliteCrawler.fetch"),
    "ww_scraper.storage": ("Storage", "Storage.dataset", "Storage.named_dataset", "Storage.kv", "Storage.named_kv",
                           "Storage.queue", "Storage.list_runs", "Storage.load_run", "Storage.delete_run", "Storage.purge",
                           "Dataset.push", "Dataset.items", "Dataset.iter_items", "Dataset.count", "Dataset.export",
                           "KeyValueStore.get", "KeyValueStore.set", "KeyValueStore.keys",
                           "RequestQueue.add", "RequestQueue.fetch_next", "RequestQueue.mark_handled"),
    "ww_scraper.reading": ("open_page", "load_page", "Page.read", "Page.check", "Page.hidden"),
    "ww_scraper.archive": ("replay", "verify"),
    "ww_scraper.client": ("Client", "Client.start", "Client.run", "Client.wait", "Client.call", "Client.call_items",
                          "Client.abort", "Client.items", "Client.record"),
}
CONTEXT = ("dataset", "input", "kv", "log", "queue", "stats", "storage", "stored")     # what the ctx of an actor has besides
_LIMITS = {"minimum": 1, "minLength": 1, "minItems": 1, "maximum": -1, "maxLength": -1, "maxItems": -1}   # 1: a rise narrows
_KEPT = ("type", "enum", "default", "pattern", *_LIMITS)


# --- what there is ----------------------------------------------------------------------------

def reduced(schema: dict) -> dict:
    """A JSON schema without what only people read."""
    out = {key: schema[key] for key in _KEPT if key in schema}
    if schema.get("required"):
        out["required"] = sorted(schema["required"])
    if isinstance(schema.get("properties"), dict):
        out["properties"] = {name: reduced(field) for name, field in sorted(schema["properties"].items())}
    if isinstance(schema.get("items"), dict):
        out["items"] = reduced(schema["items"])
    return out


def _actors(actors) -> dict:
    return {a.name: {"input": reduced(a.input_schema), "item": reduced((a.dataset_schema or {}).get("fields") or {})}
            for a in sorted(actors, key=lambda a: a.name)}


def _tools(tools) -> dict:
    return {t["name"]: {"input": reduced(t["inputSchema"]), "output": reduced(t.get("outputSchema") or {})}
            for t in sorted(tools, key=lambda t: t["name"])}


def _http(paths: dict) -> dict:
    return {f"{method.upper()} {path}": sorted(p["name"] for p in op.get("parameters", ()) if p["in"] == "query")
            for path, ops in sorted(paths.items()) for method, op in sorted(ops.items())}


def _cli(parser, name="") -> dict:
    out, here = {}, {"arguments": [], "options": {}}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for command, sub in sorted(action.choices.items()):
                out.update(_cli(sub, f"{name} {command}".strip()))
        elif isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
            continue
        elif action.option_strings:
            has = {"value": action.nargs != 0, "number": action.type in (int, float), "required": action.required,
                   "repeats": isinstance(action, argparse._AppendAction), "choices": action.choices, "default": action.default}
            here["options"][action.option_strings[-1]] = {k: v for k, v in has.items() if v not in (None, False, [])}
        else:
            here["arguments"].append({"name": action.dest, "required": action.nargs not in ("?", "*")})
    if name:
        out[name] = here
    return out


def _python(names: dict) -> dict:
    out = {}
    for module, members in names.items():
        for member in members:
            target = importlib.import_module(module)
            for part in member.split("."):
                target = getattr(target, part)
            out[f"{module}.{member}"] = [
                {"name": p.name, "kind": p.kind.name.lower().replace("_", " "),
                 **({} if p.default is p.empty else {"default": re.sub(r" at 0x[0-9a-f]+", "", repr(p.default))})}
                for p in inspect.signature(target).parameters.values() if p.name != "self" and p.name[0] != "_"]
    return out


def surface() -> dict:
    """The contract of this version."""
    from .__main__ import _parser
    from .actor import RUN_OPTIONS_SCHEMA
    from .actors import ACTORS
    from .mcp import LEGACY, MODERN
    from .mcp_tools import TOOLS
    from .openapi import spec
    from .webhooks import CHECKS_FAILED, EVENTS, START_EVENTS
    builtin = [a for a in ACTORS.values() if type(a).__module__.startswith("ww_scraper.")]
    return {"contract": FORMAT, "version": __version__,
            "events": sorted([*EVENTS.values(), CHECKS_FAILED, *START_EVENTS]),
            "mcpVersions": [MODERN, *LEGACY], "context": sorted(CONTEXT),
            "run": reduced(RUN), "runOptions": reduced(RUN_OPTIONS_SCHEMA)["properties"],
            "records": {key: reduced(schema) for key, schema in RECORDS.items()},
            "actors": _actors(builtin), "mcpTools": _tools(TOOLS), "http": _http(spec()["paths"]),
            "cli": _cli(_parser()), "python": _python(PYTHON)}


# --- what no longer holds ---------------------------------------------------------------------

def _types(schema: dict) -> set:
    kinds = schema.get("type")
    kinds = {kinds} if isinstance(kinds, str) else set(kinds or ())
    return kinds | {"integer"} if "number" in kinds else kinds


def _list(values) -> str:
    return ", ".join(sorted(str(v) for v in values))


def _default(schema: dict) -> str:
    return json.dumps(schema["default"]) if "default" in schema else "none"


def _taken(old: dict, new: dict, where: str) -> list:
    """An input: whatever was accepted must be accepted still, and mean the same."""
    out = []
    gone, was, now = _types(old) - _types(new), old.get("enum"), new.get("enum")
    if gone and _types(new):
        out.append(f"{where}: takes no {_list(gone)} any more")
    if now is not None and (was is None or set(map(str, was)) - set(map(str, now))):
        out.append(f"{where}: takes only {_list(now)}")
    for limit, way in _LIMITS.items():
        a, b = old.get(limit), new.get(limit)
        if b is not None and (a is None or (b - a) * way > 0):
            out.append(f"{where}: {limit} is {b}" + (f", was {a}" if a is not None else ""))
    if new.get("pattern") not in (None, old.get("pattern")):
        out.append(f"{where}: the pattern has changed")
    if _default(old) != _default(new):
        out.append(f"{where}: the default is {_default(new)}, was {_default(old)}")
    fields, have = old.get("properties", {}), new.get("properties", {})
    out += [f"{where}: {name} is gone" for name in fields if name not in have]
    out += [f"{where}: {name} is required now" for name in new.get("required", ()) if name not in old.get("required", ())]
    for name in fields:
        if name in have:
            out += _taken(fields[name], have[name], f"{where} {name}")
    if "items" in old and "items" in new:
        out += _taken(old["items"], new["items"], f"{where}[]")
    return out


def _given(old: dict, new: dict, where: str) -> list:
    """An output: whatever a reader was told to expect must still come, and nothing else in its place."""
    out = []
    more, was, now = _types(new) - _types(old), old.get("enum"), new.get("enum")
    if _types(old) and (more or not _types(new)):
        out.append(f"{where}: can be {_list(more) or 'anything'} now")
    if was is not None and (now is None or set(map(str, now)) - set(map(str, was))):
        out.append(f"{where}: can be {_list(set(map(str, now or ['anything'])) - set(map(str, was)))} now")
    fields, have = old.get("properties", {}), new.get("properties", {})
    out += [f"{where}: {name} is gone" for name in fields if name not in have]
    out += [f"{where}: {name} can be missing now" for name in old.get("required", ())
            if name not in new.get("required", ()) and (name in have or name not in fields)]
    for name in fields:
        if name in have:
            out += _given(fields[name], have[name], f"{where} {name}")
    if "items" in old:
        out += _given(old["items"], new.get("items", {}), f"{where}[]")
    return out


def _command(old: dict, new: dict, where: str) -> list:
    out = []
    for flag, was in old["options"].items():
        now = new["options"].get(flag)
        if now is None:
            out.append(f"{where}: {flag} is gone")
            continue
        if bool(was.get("value")) != bool(now.get("value")):
            out.append(f"{where}: {flag} takes {'a' if now.get('value') else 'no'} value now")
        elif now.get("number") and not was.get("number"):
            out.append(f"{where}: {flag} takes only numbers now")
        if was.get("repeats") and not now.get("repeats"):
            out.append(f"{where}: {flag} can be given only once now")
        if now.get("choices") and (not was.get("choices") or set(was["choices"]) - set(now["choices"])):
            out.append(f"{where}: {flag} takes only {_list(now['choices'])}")
        if was.get("default") != now.get("default"):
            out.append(f"{where}: the default of {flag} is {now.get('default')}, was {was.get('default')}")
    out += [f"{where}: {flag} is required now" for flag, now in new["options"].items()
            if now.get("required") and not old["options"].get(flag, {}).get("required")]
    were, are = old["arguments"], new["arguments"]
    if len(are) < len(were) or any(a["required"] and (i >= len(were) or not were[i]["required"]) for i, a in enumerate(are)):
        out.append(f"{where}: its arguments are {_list(a['name'] for a in are) or 'gone'} now")
    return out


def _function(old: list, new: list, where: str) -> list:
    have, out = {p["name"]: p for p in new}, []
    any_name = any(p["kind"] == "var keyword" for p in new)
    for p in old:
        now = have.get(p["name"])
        if now is None:
            if p["kind"] != "keyword only" or not any_name:
                out.append(f"{where}: {p['name']} is gone")
        elif p["kind"] == "positional or keyword" != now["kind"]:
            out.append(f"{where}: {p['name']} is {now['kind']} now")
        elif p.get("default") != now.get("default"):
            out.append(f"{where}: the default of {p['name']} is {now.get('default', 'gone')}, was {p.get('default', 'none')}")
    names = [p["name"] for p in old]
    out += [f"{where}: {p['name']} is required now" for p in new
            if p["name"] not in names and "default" not in p and not p["kind"].startswith("var")]
    places = [p["name"] for p in new if p["kind"] == "positional or keyword"]
    kept = [n for n in names if n in places]
    if places[:len(kept)] != kept:
        out.append(f"{where}: the order of its parameters has changed")
    return out


def breaks(old: dict, new: dict) -> list:
    """What does not hold any more for someone who relies on the old contract, a sentence each."""
    out = []

    def both(part: str, what: str, compare):
        now = new.get(part, {})
        for name, value in old.get(part, {}).items():
            if name in now:
                out.extend(compare(value, now[name], f"{what} {name}"))
            else:
                out.append(f"{what} {name} is gone")

    def in_and_out(result: str):
        return lambda was, now, where: [*_taken(was["input"], now["input"], f"{where}: input"),
                                        *_given(was[result], now[result], f"{where}: {result}")]
    both("actors", "actor", in_and_out("item"))
    both("runOptions", "run option", _taken)
    both("records", "record", _given)
    both("mcpTools", "MCP tool", in_and_out("output"))
    both("http", "HTTP", lambda was, now, where: [f"{where}: {p} is gone" for p in was if p not in now])
    both("cli", "command", _command)
    both("python", "function", _function)
    out += _given(old.get("run", {}), new.get("run", {}), "run record")
    for part, what in (("events", "event {}"), ("context", "ctx.{}"), ("mcpVersions", "MCP {}")):
        out += [what.format(name) + " is gone" for name in old.get(part, ()) if name not in new.get(part, ())]
    return out


def load(path) -> dict:
    """A contract that was kept in a file."""
    with open(path, encoding="utf-8") as fh:
        kept = json.load(fh)
    if not isinstance(kept, dict) or kept.get("contract") != FORMAT:
        raise ValueError(f"{path} is not a contract this version can read (ww-scraper contract > FILE writes one)")
    return kept


def dumps(contract: dict) -> str:
    """As JSON with one line for each actor, tool, command or function: a change is one line of a diff."""
    def one(value) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    def part(value) -> str:
        if not isinstance(value, dict):
            return one(value)
        return "{\n" + ",\n".join(f"  {one(k)}: {one(v)}" for k, v in sorted(value.items())) + "\n }"
    return "{\n" + ",\n".join(f" {one(k)}: {part(v)}" for k, v in contract.items()) + "\n}\n"
