"""The tree ww-scraper builds from a page against the parser tests of web-platform-tests.

    python measurements/html-tree/run.py DIR [--show N] [--json results.json]

DIR holds the .dat files of html/syntax/parsing/resources in https://github.com/web-platform-tests/wpt. Each
test in them is a piece of HTML and the tree a browser has to build from it. README.md says what is compared.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ww_scraper import __version__  # noqa: E402
from ww_scraper.tree import Node, _TreeBuilder  # noqa: E402

# A page may leave these out and a browser adds them; ww-scraper does not, so they are taken out on both sides.
IMPLIED = {"html", "head", "body", "tbody", "colgroup", "content"}
# With scripts on, their content is text; ww-scraper reads the markup in it all the same.
WITHOUT_SCRIPTS = ("noscript", "noembed", "noframes")
_PART = re.compile(r"#(errors|new-errors|document-fragment|script-off|script-on|document)")


def tests(path: Path):
    """[{part of the test: its lines}]"""
    out, part = [], None
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line == "#data":
            out.append({"data": []})
            part = "data"
        elif _PART.fullmatch(line):
            part = line[1:]
            out[-1][part] = []
        elif part:
            out[-1][part].append(line)
    return out


def expected(lines) -> Node:
    """The dump of a tree, one node per line, two spaces for each level."""
    root, i = Node("#root"), 0
    stack = [(-1, root)]

    def add(depth, child):
        while stack[-1][0] >= depth:
            stack.pop()
        stack[-1][1].children.append(child)

    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.startswith("|"):
            continue
        body = line[2:].lstrip(" ")
        depth = (len(line) - 2 - len(body)) // 2
        if body.startswith('"'):                                    # a text may go over several lines
            while i < len(lines) and lines[i] and not lines[i].startswith("|") or body == '"' or not body.endswith('"'):
                body += "\n" + lines[i]
                i += 1
            add(depth, body[1:-1])
        elif body.startswith(("<!", "<?")):
            continue
        elif body.startswith("<") and body.endswith(">") or body == "content":
            space, _, name = body.strip("<>").rpartition(" ")
            node = Node(name.lower(), {"#": space} if space else None)      # <svg path>, <math mi>
            add(depth, node)
            stack.append((depth, node))
        elif "=" in body:
            while stack[-1][0] >= depth:
                stack.pop()
            name, _, value = body.partition("=")
            stack[-1][1].attrs[name] = value.strip('"')
    return root


def plain(node, foreign=False, first_line=False):
    """Nested lists: ["tag name=value", child, ...], texts next to each other as one."""
    out = []

    def add(child):
        if isinstance(child, str) and out and isinstance(out[-1], str):
            out[-1] += child
        else:
            out.append(child)

    for c in node.children:
        if isinstance(c, str):
            add(c.replace("\0", "").replace("\ufffd", "").replace("\r", "\n"))
        elif c.tag in IMPLIED and not foreign:
            for child in plain(c):
                add(child)
        elif c.tag == "input":
            continue
        elif c.tag in WITHOUT_SCRIPTS:
            add([c.tag])
        else:
            other = foreign or c.tag in ("svg", "math")
            attrs = "" if other else "".join(f" {k}={v!r}" for k, v in sorted(c.attrs.items()) if k.isascii())
            children = plain(c, other)
            if c.tag in ("pre", "listing", "textarea") and children and isinstance(children[0], str):
                children[0] = children[0].lstrip("\n")
            add([c.tag + attrs, *(x for x in children if x)])
    return [x for x in out if not isinstance(x, str) or x.strip(" \t\n\f")]


def main():
    ap = argparse.ArgumentParser(description=__doc__.partition("\n\n")[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("--show", type=int, default=0, metavar="N", help="print the first N tests with another tree")
    ap.add_argument("--json", type=Path, metavar="FILE", help="write the counts to this file")
    a = ap.parse_args()
    files, skipped, shown = {}, {"fragments": 0, "scripts off": 0, "scripts change the page": 0}, 0
    for path in sorted(a.folder.glob("*.dat")):
        same = other = 0
        for t in tests(path):
            reason = ("fragments" if "document-fragment" in t else "scripts off" if "script-off" in t
                      else "scripts change the page" if path.name.startswith("scripted") else "")
            if reason or "document" not in t:
                skipped[reason] += bool(reason)
                continue
            source, builder = "\n".join(t["data"]), _TreeBuilder()
            builder.parse(source)
            ours, theirs = plain(builder.root), plain(expected(t["document"]))
            if ours == theirs:
                same += 1
                continue
            other += 1
            if shown < a.show:
                shown += 1
                print(f"{path.name}: {source!r}\n    expected   {theirs}\n    ww-scraper {ours}")
        if same or other:
            data = path.read_bytes()
            files[path.name] = {"blob": hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest(), "same": same, "other": other}
    result = {"date": datetime.date.today().isoformat(), "wwScraper": __version__, "python": sys.version.split()[0],
              "same": sum(f["same"] for f in files.values()), "other": sum(f["other"] for f in files.values()),
              "skipped": skipped, "files": files}
    print({k: v for k, v in result.items() if k != "files"})
    if a.json:
        a.json.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
