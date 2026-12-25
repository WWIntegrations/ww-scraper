"""`ww-scraper schedule` only PRINTS a crontab line and a launchd plist. Installing either is
the operator's decision; ww-scraper never installs persistence by itself.

The target is an actor with an input, or a saved task (`--task NAME`). Besides 5-field
expressions, the macros @hourly, @daily (@midnight), @weekly, @monthly and @yearly
(@annually) are accepted. Times are the machine's local time; `--tz` adds a CRON_TZ line
for cron implementations that read it (launchd always uses local time)."""
from __future__ import annotations

import hashlib
import itertools
import shlex
import sys
from pathlib import Path

from . import jsontext

_FIELDS = (("Minute", 0, 59), ("Hour", 0, 23), ("Day", 1, 31), ("Month", 1, 12), ("Weekday", 0, 7))
_NAMES = {"Month": "jan feb mar apr may jun jul aug sep oct nov dec".split(),
          "Weekday": "sun mon tue wed thu fri sat".split()}
_LAST_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
MOST_TIMES = 500                        # launchd wants every time of a schedule written out
MACROS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *",
          "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *",
          "@annually": "0 0 1 1 *"}


def _values(field: str, name: str, low: int, high: int):
    """The numbers a cron field stands for (1-5, */15, mon,fri), or None for every one."""
    def number(text: str) -> int:
        if text.isascii() and text.isdigit() and low <= int(text) <= high:
            return int(text)
        if text.lower() in _NAMES.get(name, ()):
            return _NAMES[name].index(text.lower()) + low
        raise ValueError(f"cron expression: {name.lower()} {text!r} is not one of {low}-{high}")

    if field == "*":
        return None
    out = set()
    for part in field.split(","):
        span, slash, step = part.partition("/")
        first, dash, last = span.partition("-")
        if slash and not (step.isascii() and step.isdigit() and int(step) and (dash or span == "*")):
            raise ValueError(f"cron expression: {name.lower()} {part!r}: a step is written like */15 or 8-18/2")
        start, stop = (low, high) if span == "*" else (number(first), number(last if dash else first))
        if start > stop:
            raise ValueError(f"cron expression: {name.lower()} {part!r} ends before it begins")
        out.update(range(start, stop + 1, int(step or 1)))
    return sorted({n % 7 for n in out} if name == "Weekday" else out)      # 7 is Sunday, like 0


def _times(cron: str) -> list:
    """The values of the five fields. ValueError for a schedule that never comes, such as 31 February."""
    fields = expand_macro(cron).split()
    times = [_values(field, *spec) for field, spec in zip(fields, _FIELDS)]
    _, _, days, months, _ = times
    if days and fields[4].startswith("*") and not any(
            days[0] <= _LAST_DAYS[month - 1] for month in months or range(1, 13)):
        raise ValueError(f"cron expression: no month in {fields[3]!r} has a day {fields[2]}")
    return times


def expand_macro(cron: str) -> str:
    cron = " ".join(str(cron).split())
    if cron.startswith("@"):
        if cron.lower() not in MACROS:
            raise ValueError(f"unknown cron macro {cron!r} (use {', '.join(MACROS)})")
        return MACROS[cron.lower()]
    if len(cron.split()) != 5:
        raise ValueError("cron expression needs 5 fields, e.g. '0 6 * * 1', or a macro like @daily")
    return cron


def expand_cron(cron: str) -> str:
    """A macro to its 5 fields; a 5-field expression unchanged; anything else is refused."""
    _times(cron)
    return expand_macro(cron)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _plist_value(v, indent: int) -> list:
    pad = "\t" * indent
    if isinstance(v, bool):
        return [f"{pad}<{'true' if v else 'false'}/>"]
    if isinstance(v, int):
        return [f"{pad}<integer>{v}</integer>"]
    if isinstance(v, str):
        return [f"{pad}<string>{_esc(v)}</string>"]
    if isinstance(v, list):
        return [f"{pad}<array>"] + [ln for x in v for ln in _plist_value(x, indent + 1)] + [f"{pad}</array>"]
    if isinstance(v, dict):
        out = [f"{pad}<dict>"]
        for k, x in v.items():
            out.append(f"{pad}\t<key>{_esc(k)}</key>")
            out += _plist_value(x, indent + 1)
        return out + [f"{pad}</dict>"]
    raise TypeError(type(v))


def plist_dumps(obj: dict) -> str:
    """Minimal XML property-list writer (dict/list/str/int/bool). plistlib is avoided on
    purpose: it imports the expat parser even for writing."""
    head = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0">\n')
    return head + "\n".join(_plist_value(obj, 0)) + "\n</plist>\n"


def _one_line(input_json: str) -> str:
    """The input as JSON on one line: a line break in a crontab begins the next job."""
    data = jsontext.loads(input_json)
    line = jsontext.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return line if line.isprintable() else jsontext.dumps(data, ensure_ascii=True, separators=(",", ":"))


def _storage(workdir, storage=None) -> str:
    return str(storage or Path(workdir) / "storage")


def _command(actor, input_json, workdir, python, task=None, storage=None) -> list:
    own = ["task", "run", task] if task else ["run", actor, "--input", _one_line(input_json)]
    command = [python or sys.executable, "-m", "ww_scraper", *own, "--storage", _storage(workdir, storage)]
    for word in (workdir, *command):
        if not all(ch.isprintable() for ch in word):
            raise ValueError(f"a schedule cannot hold a name with a line break or another control character: {word!r}")
    return command


def _label(actor, task=None, input_json="{}"):
    if task:
        return f"io.github.wwintegrations.ww-scraper.task.{task}"
    # launchd knows a job by its label: two inputs of one actor are two jobs
    data = _one_line(input_json)
    own = "" if data == "{}" else "." + hashlib.sha256(data.encode()).hexdigest()[:8]
    return f"io.github.wwintegrations.ww-scraper.{actor}{own}"


def cron_line(actor: str, input_json: str, cron: str, workdir: str, python: str = None,
              log: str = None, task: str = None, storage: str = None) -> str:
    cron = expand_cron(cron)
    log = log or str(Path(_storage(workdir, storage)) / "schedule.log")
    cmd = " ".join(shlex.quote(c) for c in _command(actor, input_json, workdir, python, task, storage))
    line = f"{cron} cd {shlex.quote(workdir)} && {cmd} >> {shlex.quote(log)} 2>&1"
    return line.replace("%", "\\%")  # % is special in crontab


def _calendar(cron: str):
    """A schedule as launchd wants it: a dict of numbers for every time, or one dict."""
    minutes, hours, days, months, weekdays = _times(cron)
    if days and weekdays:
        if any(field.startswith("*") for field in expand_macro(cron).split()[2:5:2]):
            raise ValueError("launchd: it has no way to say 'this day of the month and this weekday'; use the cron line instead")
        both = [(minutes, hours, days, months, None), (minutes, hours, None, months, weekdays)]     # cron takes either
    else:
        both = [(minutes, hours, days, months, weekdays)]
    out = [{name: value for (name, _, _), value in zip(_FIELDS, values) if value is not None}
           for fields in both for values in itertools.product(*(field or [None] for field in fields))]
    if len(out) > MOST_TIMES:
        raise ValueError(f"launchd: this schedule would have to be written as {len(out)} times; use the cron line instead")
    return out[0] if len(out) == 1 else out


def launchd_plist(actor: str, input_json: str, cron: str, workdir: str, python: str = None,
                  label: str = None, task: str = None, storage: str = None) -> str:
    log = str(Path(_storage(workdir, storage)) / "schedule.log")
    return plist_dumps({
        "Label": label or _label(actor, task, input_json),
        "ProgramArguments": _command(actor, input_json, workdir, python, task, storage),
        "WorkingDirectory": workdir,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "RunAtLoad": False,
        "StartCalendarInterval": _calendar(cron),
    })


def render(actor, input_json, cron, workdir, python=None, task=None, tz=None, storage=None, notes=()) -> str:
    """notes: more lines of comment."""
    label = _label(actor, task, input_json)
    target = f"task {task}" if task else f"actor {actor}"
    out = [f"# {target}, schedule {cron!r} = {expand_cron(cron)!r}", *(f"# {note}" for note in notes)]
    if tz:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError(f"unknown time zone: {tz!r}") from None
        out += [f"# times are in {tz}; CRON_TZ is read by cronie and some other cron daemons,",
                "# not by macOS cron or launchd, which use the machine's local time", f"CRON_TZ={tz}"]
    else:
        out.append("# times are the machine's local time zone (pass --tz to name another one)")
    line = cron_line(actor, input_json, cron, workdir, python, task=task, storage=storage)
    out += [f"# the log of the runs is written to this folder: mkdir -p {shlex.quote(_storage(workdir, storage))}",
            "# crontab line (install yourself with `crontab -e`):", line, ""]
    try:
        plist = launchd_plist(actor, input_json, cron, workdir, python, label, task=task, storage=storage)
        out += [f"# launchd plist (save as ~/Library/LaunchAgents/{label}.plist, then",
                f"#   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{label}.plist):",
                plist]
    except ValueError as e:
        out.append(f"# launchd: {e}")
    out.append("# Nothing was installed. Scheduling is the operator's decision.")
    return "\n".join(out)
