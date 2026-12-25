"""Tasks: a saved input plus run options for one actor, run by name.

    storage/tasks/<name>.json   {"name", "actId", "input", "options", "createdAt", "modifiedAt"}

`ww-scraper task run jobs-python-remote` instead of pasting the same JSON every week; a
schedule can point at a task (`ww-scraper schedule --task NAME`). The input is validated
against the actor's schema when the task is saved and again when it runs.
"""
from __future__ import annotations

import contextlib
import json

from . import jsontext
from .actor import (RUN_OPTIONS_SCHEMA, InputError, _now, fill_secrets, get_actor, run_actor, secret_fields,
                    split_options, validate_input)
from .storage import Storage, StorageError, atomic_write, check_name, inside


class TaskError(ValueError):
    pass


def _path(storage: Storage, name: str):
    try:
        check_name(name)
    except StorageError as e:
        raise TaskError(str(e).replace("storage name", "task name")) from None
    return inside(storage.root, "tasks", f"{name}.json")


def check_input(actor, data, options=None, lang=None):
    """(input, run options) of a run to come. Raises InputError when the actor would not take them."""
    data, opts, errors = split_options(actor, data, options, lang)
    _, input_errors = validate_input(actor.input_schema, fill_secrets(actor, data), lang)
    if errors + input_errors:
        raise InputError(errors + input_errors)
    return data, opts


def save_task(storage: Storage, name: str, actor_name: str, input=None, options=None,
              lang=None) -> dict:
    """Create or replace a task. Raises TaskError (name, actor) or InputError (input)."""
    path = _path(storage, name)
    actor = get_actor(actor_name)
    if actor is None:
        from .actors import unknown_actor
        raise TaskError(unknown_actor(actor_name))
    data, opts = check_input(actor, input or {}, options, lang)
    # a secret is never written to disk: a task run reads it from the field's env variable
    data = {k: v for k, v in data.items() if k not in secret_fields(actor.input_schema)}
    prev = {}
    with contextlib.suppress(TaskError):        # a damaged one is replaced
        prev = load_task(storage, name) or prev
    task = {"name": name, "actId": actor.name, "input": data, "options": opts,
            "createdAt": prev.get("createdAt") or _now(), "modifiedAt": _now()}
    atomic_write(path, jsontext.encode(task, indent=2))
    return task


def load_task(storage: Storage, name: str):
    """The task, or None. It has the name of its file, whatever it says itself."""
    path = _path(storage, name)
    if not path.is_file():
        return None
    try:
        task = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        task = None
    if not isinstance(task, dict) or not isinstance(task.get("actId"), str) or not all(
            isinstance(task.get(part) or {}, dict) for part in ("input", "options")):
        raise TaskError(f"{path} is damaged: it holds no task")
    return {**task, "name": name}


def list_tasks(storage: Storage) -> list:
    folder = storage.root / "tasks"
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.glob("*.json")):
        with contextlib.suppress(TaskError, StorageError):      # damaged, no name of a task, or a link out of the storage
            out.append(load_task(storage, p.stem))
    return out


def delete_task(storage: Storage, name: str) -> bool:
    path = _path(storage, name)
    if not path.is_file():
        return False
    path.unlink()
    return True


def task_run_args(storage: Storage, name: str, input_override=None, options=None):
    """(actor name, merged input, merged options) for a run of the task. The override is
    merged over the saved input key by key; options given here win over the task's."""
    task = load_task(storage, name)
    if task is None:
        raise TaskError(f"unknown task: {name} (see `ww-scraper task list`)")
    if input_override is not None and not isinstance(input_override, dict):
        raise InputError(["input override must be a JSON object"])
    data = dict(task.get("input") or {}, **(input_override or {}))
    actor = get_actor(task["actId"])
    if actor is None:                           # of a file or a package that is not loaded here
        from .actors import unknown_actor
        raise TaskError(f"task {name}: {unknown_actor(task['actId'])}")
    own = actor.input_schema.get("properties", {})
    # a run option among the input given now is one given now, too
    given = {k: data.pop(k) for k in RUN_OPTIONS_SCHEMA["properties"] if k in (input_override or {}) and k not in own}
    opts = dict(task.get("options") or {})
    for more in (given, options or {}):
        opts.update({k: v for k, v in more.items() if v is not None})
    return task["actId"], data, opts


def run_task(storage: Storage, name: str, input_override=None, options=None, **kwargs) -> dict:
    """Run a saved task synchronously and return the final run record (with taskName)."""
    actor, data, opts = task_run_args(storage, name, input_override, options)
    return run_actor(actor, data, storage, options=opts, task_name=name, **kwargs)
