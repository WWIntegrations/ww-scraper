"""Tasks (saved inputs run by name) and schedules that point at a task - offline."""
import datetime
import json
import os
import plistlib
import subprocess

import pytest

from ww_scraper.__main__ import main
from ww_scraper.actor import Actor, InputError
from ww_scraper.actors import ACTORS
from ww_scraper.schedule import cron_line, expand_cron, launchd_plist, render
from ww_scraper.storage import Storage
from ww_scraper.tasks import TaskError, list_tasks, load_task, run_task, save_task


class Echo(Actor):
    name = "test-echo"
    input_schema = {"type": "object", "required": ["words"], "properties": {
        "words": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "upper": {"type": "boolean", "default": False}}}

    def run(self, ctx):
        for w in ctx.input["words"]:
            ctx.push_data({"word": w.upper() if ctx.input["upper"] else w})


@pytest.fixture(autouse=True)
def actor(monkeypatch):
    monkeypatch.setitem(ACTORS, Echo.name, Echo())


def test_save_list_and_run_a_task(storage):
    t = save_task(storage, "greet", "test-echo", {"words": ["hi", "yo"], "timeoutSecs": 30})
    assert t["input"] == {"words": ["hi", "yo"]} and t["options"] == {"timeoutSecs": 30.0}
    assert [x["name"] for x in list_tasks(storage)] == ["greet"]
    rec = run_task(storage, "greet")
    assert rec["status"] == "SUCCEEDED" and rec["taskName"] == "greet"
    assert rec["options"] == {"timeoutSecs": 30.0}
    assert [i["word"] for i in storage.dataset(rec["id"]).items()] == ["hi", "yo"]
    rec = run_task(storage, "greet", {"upper": True}, {"datasetName": "greetings"})
    assert [i["word"] for i in storage.dataset(rec["id"]).items()] == ["HI", "YO"]
    assert rec["options"] == {"timeoutSecs": 30.0, "datasetName": "greetings"}
    assert load_task(storage, "greet")["input"] == {"words": ["hi", "yo"]}   # override not saved


def test_task_input_is_validated_when_saved_and_run(storage):
    with pytest.raises(InputError):
        save_task(storage, "bad", "test-echo", {"words": []})
    with pytest.raises(TaskError):
        save_task(storage, "x", "no-such-actor", {})
    with pytest.raises(TaskError):
        save_task(storage, "../evil", "test-echo", {"words": ["a"]})
    save_task(storage, "ok", "test-echo", {"words": ["a"]})
    with pytest.raises(InputError):
        run_task(storage, "ok", {"words": "not a list"})
    with pytest.raises(TaskError):
        run_task(storage, "missing")


def test_task_cli(storage, capsys):
    st = ["--storage", str(storage.root)]
    assert main(["task", "save", "cli", "test-echo", "--input", '{"words": ["a"]}', "--timeout", "60", *st]) == 0
    assert main(["task", "list", *st]) == 0
    out = capsys.readouterr().out
    assert "cli" in out and "test-echo" in out and "timeoutSecs=60.0" in out
    assert main(["task", "run", "cli", "--input", '{"words": ["b", "c"]}', "--quiet", *st]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["taskName"] == "cli" and rec["itemCount"] == 2
    assert main(["task", "show", "cli", *st]) == 0 and '"actId": "test-echo"' in capsys.readouterr().out
    assert main(["task", "run", "nope", *st]) == 2
    assert main(["task", "save", "bad", "test-echo", "--input", "{}", *st]) == 2
    assert "words: field is required" in capsys.readouterr().err
    assert main(["task", "delete", "cli", *st]) == 0
    assert main(["task", "delete", "cli", *st]) == 2


def test_schedule_macros_task_target_and_time_zone(storage, tmp_path, capsys):
    assert expand_cron("@daily") == "0 0 * * *" and expand_cron("@hourly") == "0 * * * *"
    assert expand_cron(" 0  6 * * 1 ") == "0 6 * * 1"
    with pytest.raises(ValueError):
        expand_cron("@reboot")
    line = cron_line(None, "{}", "@weekly", "/srv/l", "/usr/bin/python3", task="greet")
    assert line.startswith("0 0 * * 0 cd /srv/l && /usr/bin/python3 -m ww_scraper task run greet --storage ")
    pl = "".join(launchd_plist(None, "{}", "@daily", "/srv/l", "/usr/bin/python3", task="greet").split())
    assert "<string>task</string><string>run</string><string>greet</string>" in pl
    assert "io.github.wwintegrations.ww-scraper.task.greet" in pl
    out = render(None, "{}", "@monthly", "/srv/l", task="greet", tz="Europe/Warsaw")
    assert "CRON_TZ=Europe/Warsaw" in out and "Nothing was installed" in out
    assert "machine's local time zone" in render("test-echo", "{}", "@daily", "/srv/l")
    with pytest.raises(ValueError):
        render("test-echo", "{}", "@daily", "/srv/l", tz="Mars/Base")

    work = tmp_path / "work"
    save_task(type(storage)(work / "storage"), "greet", "test-echo", {"words": ["a"]})
    assert main(["schedule", "--task", "greet", "--cron", "@daily", "--workdir", str(work)]) == 0
    assert "task run greet" in capsys.readouterr().out
    assert main(["schedule", "--task", "missing", "--cron", "@daily", "--workdir", str(work)]) == 2
    assert main(["schedule", "--cron", "@daily"]) == 2
    assert main(["schedule", "test-echo", "--cron", "@sometimes"]) == 2


@pytest.mark.parametrize("cron", [
    "99 99 * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *", "* * * * 8", "a b c d e", "*/0 * * * *", "5/10 * * * *",
    "10-5 * * * *", "1,,2 * * * *", "0 0 31 2 *", "0 0 31 4,6 */2", "² * * * *", "* * * * mond", "0 0 1 1"])
def test_a_schedule_that_cannot_be_is_refused(cron, capsys):
    """'99 99 * * *' and '*/0' were printed as if they were fine: the first never runs, the second always."""
    with pytest.raises(ValueError):
        cron_line("test-echo", '{"words": ["a"]}', cron, "/srv/l")
    assert main(["schedule", "test-echo", "--cron", cron, "--input", '{"words": ["a"]}']) == 2
    out, err = capsys.readouterr()
    assert not out and "cron" in err


@pytest.mark.parametrize("cron", [
    "0 6 * * 1", "*/90 * * * *", "*/15 8-18/5 * * mon-fri", "30 6 1,15 * *", "0 0 29 2 *", "0 7 13 * 5", "5 4 1-7 jan,JUL sun",
    "0 9 * 2-4 0,7", "0,30 12 */10 * *", "7 7 7 7 7", "0 0 31 */3 *"])
def test_launchd_gets_the_times_of_the_cron_line(cron):
    """launchd took the 90 minutes of */90 at its word; cron runs such a job once an hour."""
    names = {n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())} | {"jan": 1, "jul": 7}

    def numbers(field, low, high):
        out = set()
        for part in field.lower().split(","):
            span, _, step = part.partition("/")
            first, _, last = (f"{low}-{high}" if span == "*" else span).partition("-")
            first, last = (int(names.get(x, x)) for x in (first, last or first))
            out.update(range(first, last + 1, int(step or 1)))
        return out

    fields = cron.split()
    minutes, hours, days, months, weekdays = (
        numbers(f, *span) for f, span in zip(fields, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))))
    calendar = plistlib.loads(launchd_plist("test-echo", "{}", cron, "/srv/l").encode())["StartCalendarInterval"]
    calendar = calendar if isinstance(calendar, list) else [calendar]
    year = [datetime.date(2028, 1, 1) + datetime.timedelta(n) for n in range(366)]
    for day in year:
        weekday = day.isoweekday() % 7
        of_month, of_week = day.day in days, bool({weekday, weekday or 7} & weekdays)
        both = "*" in (fields[2][0], fields[4][0])
        wanted = {(h, m) for h in hours for m in minutes} if day.month in months and (
            of_month and of_week if both else of_month or of_week) else set()
        got = {(h, m) for e in calendar if e.get("Month", day.month) == day.month and e.get("Day", day.day) == day.day
               and e.get("Weekday", weekday) == weekday
               for h in ([e["Hour"]] if "Hour" in e else range(24)) for m in ([e["Minute"]] if "Minute" in e else range(60))}
        assert got == wanted, day


@pytest.mark.parametrize("way", ["option", "environment", "workdir"])
def test_the_printed_command_finds_the_task(tmp_path, monkeypatch, capsys, way):
    """The task was looked up in --storage, and the printed command looked for it in <workdir>/storage."""
    place = tmp_path / ("storage" if way == "workdir" else "my data %1")
    save_task(Storage(place), "robots", "robots-audit", {"startUrls": ["http://127.0.0.1:9/"]})
    if way == "environment":
        monkeypatch.setenv("WW_SCRAPER_STORAGE_DIR", str(place))
    else:
        monkeypatch.delenv("WW_SCRAPER_STORAGE_DIR", raising=False)
    args = ["schedule", "--task", "robots", "--cron", "@daily", "--workdir", str(tmp_path)]
    assert main([*args, "--storage", str(place)] if way == "option" else args) == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if " cd " in ln)
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    env.pop("WW_SCRAPER_STORAGE_DIR", None)
    subprocess.run(["/bin/sh", "-c", line.split(" ", 5)[5].replace("\\%", "%")], env=env, timeout=60)
    [rec] = Storage(place).list_runs()
    assert rec["taskName"] == "robots" and "robots-audit" in (place / "schedule.log").read_text()
    plist = plistlib.loads(out[out.index("<?xml"):out.index("</plist>") + 8].encode())
    assert plist["ProgramArguments"][-1] == str(place)


def test_a_schedule_is_one_line_with_an_input_the_actor_takes(tmp_path, monkeypatch, capsys):
    def lines(*args):
        assert main(["schedule", "test-echo", "--cron", "@daily", *args]) == 0
        return capsys.readouterr().out.splitlines()
    given = '{\n  "words": ["a\\nb", "%"]\n}'
    [line] = [ln for ln in lines("--input", given) if ln.startswith("0 0 ")]
    assert line.endswith("2>&1") and '{"words":["a\\nb","\\%"]}' in line
    for sign in "\u2028\u2029\x85\u202e":                # line breaks and turned writing that JSON leaves as they are
        text = lines("--input", json.dumps({"words": ["a" + sign + "b"]}))
        [line] = [ln for ln in text if ln.startswith("0 0 ")]
        assert f"a\\u{ord(sign):04x}b" in line and line.endswith("2>&1") and sign not in "".join(text)
    [line] = [ln for ln in lines("--input", '{"words": ["\u017c\u00f3\u0142\u0107"]}') if ln.startswith("0 0 ")]
    assert "\u017c\u00f3\u0142\u0107" in line
    for bad in ('{"word": ["a"]}', "{}", "[1]", "{oops"):
        assert main(["schedule", "test-echo", "--cron", "@daily", "--input", bad]) == 2
    # two inputs are two jobs, and launchd knows a job by its label
    printed = [ln for word in ("a", "b") for ln in lines("--input", json.dumps({"words": [word]}))]
    assert len({ln for ln in printed if "LaunchAgents/" in ln and "save" in ln}) == 2
    for name in ("a\nb", "a\r* * * * * echo x"):
        with pytest.raises(ValueError, match="line break"):
            cron_line("test-echo", "{}", "@daily", str(tmp_path / name))
        with pytest.raises(ValueError, match="line break"):
            launchd_plist("test-echo", "{}", "@daily", "/srv/l", storage=str(tmp_path / name))


def test_a_secret_is_not_printed_in_a_schedule(monkeypatch, capsys):
    monkeypatch.setitem(Echo.input_schema["properties"], "token", {"type": "string", "secret": True, "env": "ECHO_TOKEN"})
    assert main(["schedule", "test-echo", "--cron", "@daily", "--input", '{"words": ["a"], "token": "s3cr3t"}']) == 0
    out = capsys.readouterr().out
    assert "s3cr3t" not in out and "set ECHO_TOKEN" in out
