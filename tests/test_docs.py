"""The documents say what the code does: every command, flag, example input, tool call, import, number of
actors and link in them is held against the package. Offline."""
import functools
import importlib
import json
import pathlib
import re
import shlex

import pytest

from ww_scraper.__main__ import _parser
from ww_scraper.actor import RUN_OPTIONS_SCHEMA, validate_input
from ww_scraper.actors import ACTORS
from ww_scraper.mcp_tools import TOOLS

ROOT = pathlib.Path(__file__).resolve().parent.parent
FOLDERS = (".", "docs", "docs/contract", "bench/*", "measurements/*")
DOCS = [str(p.relative_to(ROOT)) for folder in FOLDERS for p in sorted(ROOT.glob(f"{folder}/*.md"))]
NOW = [name for name in DOCS if name != "CHANGELOG.md"]         # that one tells of earlier versions too
SHELL = {"|", ">", ">>", "<", "&", "&&", "||", ";", "2>"}


@functools.lru_cache(None)
def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def blocks(name: str, *languages) -> list:
    return [body for language, body in re.findall(r"^```(\w*)\n(.*?)^```", text(name), re.M | re.S) if language in languages]


def prose(name: str) -> str:
    return re.sub(r"`[^`\n]*`", "", re.sub(r"^```.*?^```", "", text(name), flags=re.M | re.S))


def whole(words: list) -> list:
    """An address alone is short for `read`."""
    return ["read", *words] if words[0].startswith("https://") else words


def commands(name: str) -> list:
    """What follows "ww-scraper" on every command line of a document, as the shell passes it on."""
    found, held = [], ""
    for line in "\n".join(blocks(name, "bash", "sh")).replace("\\\n", " ").split("\n"):
        held = f"{held}\n{line}" if held else line
        try:
            words = shlex.split(held, comments=True)
        except ValueError:                                      # a quotation that goes on in the next line
            continue
        held = ""
        while "ww-scraper" in words:
            words = words[words.index("ww-scraper") + 1:]
            found.append(whole(words[:next((i for i, w in enumerate(words) if w in SHELL), len(words))]))
    assert not held, held
    return found


def test_the_documents_are_found():
    assert {"README.md", "CHANGELOG.md", "docs/mcp.md", "docs/reading.md", "bench/compare/README.md"} <= set(DOCS)
    assert sum(len(commands(name)) for name in NOW) > 50


@pytest.mark.parametrize("name", NOW)
def test_every_command_line_is_one_the_program_takes(name, capsys):
    for words in commands(name):
        try:
            _parser().parse_args(words)
        except SystemExit:
            pytest.fail(f"{name}: ww-scraper {' '.join(words)}: {capsys.readouterr().err.strip()[-200:]}")


@pytest.mark.parametrize("name", NOW)
def test_commands_and_flags_named_in_the_text_exist(name):
    known = _parser()._subparsers._group_actions[0].choices
    for code in re.findall(r"`ww-scraper ([a-z][^`]*)`", text(name)):
        words = whole(shlex.split(code))
        assert words[0] in known, code
        flags = set(known[words[0]]._option_string_actions)
        assert {w for w in words[1:] if w.startswith("--")} <= flags or words[0] == "task", code


@pytest.mark.parametrize("name", NOW)
def test_example_inputs_are_valid(name):
    for words in commands(name):
        actor = words[1] if words[0] == "run" else words[3] if words[:2] == ["task", "save"] else None
        if actor in ACTORS and "--input" in words and "..." not in words:
            given = json.loads(words[words.index("--input") + 1])
            fields, options = ACTORS[actor].input_schema["properties"], RUN_OPTIONS_SCHEMA["properties"]
            validate_input(ACTORS[actor].input_schema, {k: v for k, v in given.items() if k in fields or k not in options})


@pytest.mark.parametrize("name", NOW)
def test_json_and_python_in_the_documents_work(name):
    tools = {t["name"]: t for t in TOOLS}
    for body in blocks(name, "json"):
        if "..." in body:
            continue
        value = json.loads(body if body.lstrip().startswith(("{", "[")) else "{" + body + "}")
        if isinstance(value, dict) and set(value) == {"name", "arguments"}:
            validate_input(tools[value["name"]]["inputSchema"], value["arguments"])
    for body in blocks(name, "python"):
        compile(body, name, "exec")
        for module, names in re.findall(r"^from (ww_scraper[\w.]*) import ([\w, ]+)", body, re.M):
            for one in names.split(","):
                assert hasattr(importlib.import_module(module), one.strip()), f"{module}.{one}"


def test_the_readme_lists_every_actor_once():
    table = text("README.md").split("\n## Actors\n")[1].split("```")[0]
    assert sorted(re.findall(r"^\| `([\w-]+)` ", table, re.M)) == sorted(ACTORS)


@pytest.mark.parametrize("name", NOW)
def test_the_number_of_actors_is_right(name):
    units = ["", *(f"-{u}" for u in "one two three four five six seven eight nine".split())]
    said = {f"{tens}{unit}": n + i for n, tens in ((20, "twenty"), (30, "thirty"), (40, "forty")) for i, unit in enumerate(units)}
    for word in re.findall(r"([\w-]+)\s+(?:ready|built-in)\s+actors", text(name).lower()):
        if word.isdigit() or word in said:
            assert int(said.get(word, word)) == len(ACTORS), word


def test_the_readme_names_every_command_and_every_tool():
    readme, about_mcp = text("README.md"), text("docs/mcp.md")
    for command in _parser()._subparsers._group_actions[0].choices:
        assert f"ww-scraper {command}" in readme, command
    for tool in TOOLS:
        assert f"`{tool['name']}`" in readme and f"`{tool['name']}`" in about_mcp, tool["name"]


def test_the_text_has_the_numbers_of_the_last_measurement():
    """bench/compare/versions.py writes the file. Who runs it again has to write its numbers into the text as well."""
    measured = json.loads(text("bench/compare/versions.json"))
    ours, before, other = (measured["versions"][name] for name in ("2.0.0", "1.1.0", "Scrapy"))

    def every(row, key) -> str:
        return " to ".join(dict.fromkeys(f"{n:,}" for n in (min(row[key]), max(row[key]))))

    def line(title, cell) -> str:
        return f"| {title} | {cell(ours)} | {cell(before)} | {cell(other)} |"

    readme, compared = text("README.md"), text("bench/compare/README.md")
    assert f"{measured['date']}, median of {measured['repeat']}" in compared
    for title, cell in (("Page downloads (of 200 pages)", lambda r: every(r, "page_downloads_all")),
                        ("Requests to the server in total", lambda r: every(r, "requests_all")),
                        ("Items", lambda r: f"{r['items']:,}"),
                        ("Wall time", lambda r: f"{r['wall_secs']:.2f} s"),
                        ("CPU time", lambda r: f"{r['cpu_secs']:.2f} s"),
                        ("Peak memory", lambda r: f"{r['peak_rss_mb']:.0f} MB")):
        assert line(title, cell) in compared
    cost = [f"{r['wall_secs']:.2f} s, {r['peak_rss_mb']:.0f} MB" for r in (ours, before, other)]
    assert f"| Time and memory for it, {measured['date']} | {cost[0]} | {cost[1]} | Scrapy 2.20.0: {cost[2]} |" in readme
    downloads = [every(r, "page_downloads_all") for r in (ours, before, other)]
    assert f"| {downloads[0]} | {downloads[1]} | Scrapy 2.20.0: {downloads[2]} |" in readme
    assert f"{ours['wall_secs']:.2f} s against {before['wall_secs']:.2f} s and {other['wall_secs']:.2f} s" in readme
    assert f"(2.0.0: {max(ours['requests_all'])})" in readme
    trees = json.loads(text("measurements/html-tree/results.json"))
    same, other = trees["same"], trees["other"]
    assert readme.count(f"in {same:,} of {same + other:,} parser tests") == 2
    assert f"| same tree | {same:,} |\n| another tree | {other} |" in text("measurements/html-tree/README.md")
    assert f"the tree is the same in {same:,} (" in text("CHANGELOG.md")


def anchors(name: str) -> set:
    """The names GitHub gives to the headings of a document."""
    found = set()
    for title in re.findall(r"^#{1,6} (.+)$", re.sub(r"^```.*?^```", "", text(name), flags=re.M | re.S), re.M):
        slug = base = re.sub(r"[^\w\- ]", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title).strip().lower()).replace(" ", "-")
        n = 0
        while slug in found:
            n += 1
            slug = f"{base}-{n}"
        found.add(slug)
    return found


@pytest.mark.parametrize("name", DOCS)
def test_links_lead_somewhere(name):
    for link in re.findall(r"\]\(([^)\s]+)\)", prose(name)) + re.findall(r'(?:src|srcset|href)="([^"]+)"', prose(name)):
        if re.match(r"[a-z]+:", link):
            continue
        path, _, place = link.partition("#")
        target = (ROOT / name).parent / path if path else ROOT / name
        assert target.exists(), link
        if place:
            assert place in anchors(str(target.resolve().relative_to(ROOT))), link
