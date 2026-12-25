"""pipeline: run actors one after another, each step's URLs feeding the next step.

    {"steps": [
      {"actor": "sitemap", "input": {"startUrls": ["https://example.com/"]}},
      {"actor": "seo-audit", "input": {"maxPages": 50}, "urlsFrom": "url", "into": "startUrls"}
    ]}

Each step is an ordinary run started with ctx.call_actor(), so it keeps every rule of its
actor. More addresses than its actor takes at a time (100 start URLs) make several runs. The items of
the last step become the pipeline's items; the record of every step is in OUTPUT. A pipeline that is
stopped and resumed goes on with the step it was at. Save a pipeline as a task to run it by name.
"""
from __future__ import annotations

from ..actor import REDACT, Actor, closest_names, get_actor, split_options, validate_input

MAX_URLS = 100              # handed on unless a step says more
MOST_URLS = 10_000


def _urls(items, field) -> list:
    out: dict = {}
    for it in items:
        v = it.get(field)
        for u in (v if isinstance(v, list) else [v]):
            if isinstance(u, str) and u.lower().startswith(("http://", "https://")):
                out[u] = None
    return list(out)


def _no_field(name: str, fields) -> str:
    near = closest_names(name, fields)
    return f"no field {name!r}" + (f" (did you mean {near[0]}?)" if near else f" (there are: {', '.join(sorted(fields))})")


class Pipeline(Actor):
    name = "pipeline"
    title = "Pipeline"
    description = ("Runs actors one after another; URLs found by one step become the start URLs "
                   "of the next. For example sitemap then seo-audit. Its items are those of the last step.")
    input_schema = {
        "type": "object",
        "required": ["steps"],
        "properties": {
            "steps": {"type": "array", "items": {"type": "object"}, "minItems": 1, "maxItems": 10,
                      "description": "[{actor, input, urlsFrom?, into?, maxUrls?}]: urlsFrom names the "
                                     "field of the previous step's items whose URLs go into the input "
                                     "field `into` (default startUrls), at most maxUrls of them (default 100)"},
            "stopOnFailure": {"type": "boolean", "default": True,
                              "description": "Stop when a step does not succeed"},
            "redactPii": dict(REDACT, description="Passed to every step that does not set its own"),
        },
    }

    @staticmethod
    def _checked(steps, redact) -> list:
        """The steps with their whole input. The whole pipeline is refused before any step runs."""
        out: list = []
        for i, step in enumerate(steps):
            actor = get_actor(step.get("actor"))
            if actor is None:
                from . import unknown_actor
                raise ValueError(f"steps[{i}].actor: " + unknown_actor(step.get("actor"), quote=True))
            if not isinstance(step.get("input", {}), dict):
                raise ValueError(f"steps[{i}].input must be an object")
            data = dict(step.get("input") or {})
            if "redactPii" in actor.input_schema.get("properties", {}):
                data.setdefault("redactPii", redact)
            step = dict(step, input=data, into=step.get("into") or "startUrls")
            probe, most = data, step.get("maxUrls", MAX_URLS)
            if step.get("urlsFrom"):
                if i == 0:
                    raise ValueError("steps[0] has no previous step to take urlsFrom")
                if not isinstance(most, int) or isinstance(most, bool) or not 1 <= most <= MOST_URLS:
                    raise ValueError(f"steps[{i}].maxUrls: must be a number from 1 to {MOST_URLS}")
                known = ((get_actor(steps[i - 1]["actor"]).dataset_schema or {}).get("fields") or {}).get("properties")
                if known and step["urlsFrom"] not in known:
                    raise ValueError(f"steps[{i}].urlsFrom: {steps[i - 1]['actor']} has " + _no_field(step["urlsFrom"], known))
                probe = {**data, step["into"]: ["https://example.com/"]}
            probe, _, errors = split_options(actor, probe)
            errors += validate_input(actor.input_schema, probe)[1]
            if errors:
                raise ValueError(f"steps[{i}].input: " + "; ".join(errors))
            out.append(dict(step, maxUrls=most))
        return out

    @staticmethod
    def _inputs(ctx, step, runs, entry) -> list:
        """The input of a step: once, or once for every part of the addresses that the runs before it found."""
        if not step.get("urlsFrom"):
            return [step["input"]]
        items = [item for run in runs for item in ctx.storage.dataset(run["defaultDatasetId"]).iter_items()]
        fields = {name for item in items for name in item}
        if items and step["urlsFrom"] not in fields:
            raise ValueError(f"step {entry['step']} ({step['actor']}): the items of the step before have "
                             + _no_field(step["urlsFrom"], fields))
        urls = _urls(items, step["urlsFrom"])
        entry["urls"], entry["urlsLeftOut"] = len(urls[:step["maxUrls"]]), len(urls[step["maxUrls"]:])
        urls = urls[:step["maxUrls"]]
        size = get_actor(step["actor"]).input_schema["properties"][step["into"]].get("maxItems") or len(urls)
        return [{**step["input"], step["into"]: urls[i:i + size]} for i in range(0, len(urls), size or 1)]

    def run(self, ctx):
        steps = self._checked(ctx.input["steps"], ctx.input["redactPii"])
        done, runs = [], []
        try:
            for n, step in enumerate(steps, 1):
                done.append({"step": n, "actor": step["actor"], "status": "SKIPPED", "runId": None})
                inputs = self._inputs(ctx, step, runs, done[-1])
                ctx.set_status_message(f"step {n}/{len(steps)}: {step['actor']}")
                runs = []
                for data in inputs:
                    if not self._call(ctx, step, data, runs, done[-1], n == len(steps)) and ctx.input["stopOnFailure"]:
                        raise RuntimeError(f"step {n} ({step['actor']}) ended {done[-1]['status']}: {done[-1]['statusMessage']}")
                if not inputs:
                    ctx.log.warning(f"step {n}: no URLs in field {step['urlsFrom']!r} of the previous step")
                    break
            ctx.set_status_message("; ".join([
                f"{sum(d['status'] != 'SKIPPED' for d in done)} step(s) done",
                *(f"step {d['step']} ({d['actor']}) skipped: the step before found no addresses for it"
                  for d in done if d["status"] == "SKIPPED"),
                *(f"step {d['step']}: {d['urlsLeftOut']} addresses beyond maxUrls={steps[d['step'] - 1]['maxUrls']} left out"
                  for d in done if d.get("urlsLeftOut"))]))
        finally:
            ctx.set_value("OUTPUT", {"steps": done})

    @staticmethod
    def _call(ctx, step, data, runs, entry, last) -> bool:
        """One run of a step. What the last step stored is stored here as well, also when this run is to stop."""
        options = None
        if last and "maxItems" in ctx.budgets:
            own = min((v for v in (step["input"].get("maxItems"), ctx.budgets["maxItems"]) if isinstance(v, int)))
            options = {"maxItems": own - sum(run["itemCount"] for run in runs)}
            if options["maxItems"] <= 0:
                return True
        before = len(ctx.called)
        try:
            ctx.call_actor(step["actor"], data, options=options)
        finally:
            for run in ctx.called[before:]:
                runs.append(run)
                worst = next((r for r in runs if r["status"] != "SUCCEEDED"), run)
                entry.update(status=worst["status"], runId=runs[0]["id"], items=sum(r["itemCount"] for r in runs),
                             statusMessage=worst.get("statusMessage") or "")
                if len(runs) > 1:
                    entry["runIds"] = [r["id"] for r in runs]
                if last:
                    if run["status"] != "SUCCEEDED":
                        ctx.for_now()           # when this run is resumed, that one goes on
                    _store(ctx, run)
        return runs[-1]["status"] == "SUCCEEDED"


def _store(ctx, run) -> None:
    strict = ctx.redact
    ctx.redact = False                      # the step already applied its own redaction
    try:
        for chunk in _chunks(ctx.storage.dataset(run["defaultDatasetId"]).iter_items()):
            ctx.push_data(chunk)
    finally:
        ctx.redact = strict


def _chunks(it, n=500):
    buf = []
    for x in it:
        buf.append(x)
        if len(buf) >= n:
            yield buf
            buf = []
    if buf:
        yield buf
