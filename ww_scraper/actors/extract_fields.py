"""extract: name the values you want on one or two example pages, get them from the others.

    {"startUrls": ["https://shop.example/"],
     "examples": [{"url": "https://shop.example/p/1", "fields": {"name": "Oak Lamp", "price": 49.99}},
                  {"url": "https://shop.example/p/2", "fields": {"name": "Steel Chair", "price": 120}}]}

The recipe is learned by ww_scraper/learn.py, without selectors and without a model, stored as
readable JSON (record RECIPE) and, with recipeName, kept for later runs. A value the signals
do not agree on is null with the reason in `issues`, never a guess."""
from __future__ import annotations

from ..actor import (AUTOSCALE, BROWSER_ACTIONS, CONCURRENCY, EVERY_ADDRESS, MIN_INTERVAL, REDACT, RENDER,
                     START_URLS, WAIT_FOR, Actor)
from ..learn import LearnError, check_recipe, drift, extract, holds, learn, repair
from ..storage import valid_id

DRIFT_SAMPLE = 30          # pages on which the recipe is judged, kept in memory to learn from
DRIFT_CHARS = 20_000_000   # of HTML held for that sample, all pages together
WEAK = 0.5                 # a signal seen on fewer than half of the pages is reported


class ExtractFields(Actor):
    name = "extract"
    title = "Extract fields by example"
    description = ("Any fields from any site: give the values shown on one or two example pages, get the same "
                   "fields from the other pages. No selectors, no model; null with a reason instead of a guess.")
    input_schema = {
        "type": "object",
        "required": ["startUrls"],
        "properties": {
            "startUrls": dict(START_URLS, maxItems=10000),
            "examples": {"type": "array", "default": [], "maxItems": 10, "items": {"type": "object"},
                         "description": "[{\"url\": page, \"fields\": {name: value as shown on it, or null}}]. "
                                        "A JSON number asks for a number. Two pages are much better than one"},
            "recipe": {"type": "object", "default": {}, "description": "A recipe from an earlier run instead of examples"},
            "recipeName": {"type": "string", "default": "", "maxLength": 60,
                           "description": "Keep the learned recipe under this name; later runs need only the name"},
            "minSignals": {"type": "integer", "default": 1, "minimum": 1, "maximum": 4,
                           "description": "Independent signals that must agree on a value; 2 gives fewer values, surer ones"},
            "maxPages": {"type": "integer", "default": 100, "minimum": 1, "maximum": 100000},
            "maxDepth": {"type": "integer", "default": 0, "minimum": 0, "maximum": 20,
                         "description": "0 reads only startUrls; more follows links on the same site"},
            "includeGlobs": {"type": "array", "items": {"type": "string"}, "default": [],
                             "description": "Follow only links that match"},
            "excludeGlobs": {"type": "array", "items": {"type": "string"}, "default": []},
            "keepEmpty": {"type": "boolean", "default": False,
                          "description": "Also store pages on which no field was found (with the reasons)"},
            "everyAddress": EVERY_ADDRESS,
            "minIntervalSecs": MIN_INTERVAL,
            "maxConcurrency": CONCURRENCY,
            "autoscaleConcurrency": AUTOSCALE,
            "render": RENDER,
            "waitForSelector": WAIT_FOR,
            "browserActions": BROWSER_ACTIONS,
            "redactPii": REDACT,
        },
    }
    dataset_schema = {
        "fields": {"type": "object", "required": ["url", "fields", "issues", "evidence"],
                   "properties": {"url": {"type": "string"}, "fields": {"type": "object"},
                                  "issues": {"type": "object"}, "evidence": {"type": "object"}}},
        "views": {"overview": {"title": "Overview", "omit": ["issues", "evidence"], "flatten": True}},
    }

    def replay_input(self, kv, data):
        """The recipe the run used, whatever was saved under its name since."""
        recipe = kv.get("RECIPE")
        return dict(data, recipe=recipe, examples=[], recipeName="") if recipe else data

    def _recipe(self, ctx, crawler):
        """(recipe, where it came from)"""
        inp, store = ctx.input, ctx.storage.kv("recipes")
        name = inp["recipeName"]
        kept = ctx.kv.get("RECIPE") if ctx.resumed else None
        if kept and not check_recipe(kept):         # one run, one recipe
            return kept, "input" if inp["recipe"] else "learned" if inp["examples"] else "saved"
        if name and not valid_id(name):
            raise ValueError("recipeName: use letters, digits, '-' and '_' only")
        if inp["recipe"]:
            recipe, source = inp["recipe"], "input"
        elif inp["examples"]:
            recipe, source = learn(self._examples(ctx, crawler)), "learned"
        elif name:
            recipe, source = store.get(name), "saved"
            if recipe is None:
                raise ValueError(f"no recipe named {name!r} yet: give examples once")
        else:
            raise ValueError("give examples, a recipe, or the recipeName of an earlier run")
        problems = check_recipe(recipe)
        if problems:
            raise ValueError("recipe: " + "; ".join(problems[:5]))
        if name and source != "saved":
            store.set(name, recipe)
        return recipe, source

    @staticmethod
    def _examples(ctx, crawler):
        out = []
        for i, ex in enumerate(ctx.input["examples"], 1):
            fields = ex.get("fields")
            if not isinstance(ex.get("url"), str) or not isinstance(fields, dict) or not fields:
                raise ValueError(f'examples[{i}]: expected {{"url": ..., "fields": {{name: value}}}}')
            for key, value in fields.items():
                if isinstance(value, bool) or not isinstance(value, (str, int, float, type(None))):
                    raise ValueError(f"examples[{i}].{key}: expected text, a number or null")
            res = crawler.fetch(ex["url"])
            if not res.ok or not res.is_html:
                raise ValueError(f"examples[{i}]: {ex['url']} could not be read: {res.error or f'HTTP {res.status}'}")
            out.append((res.final_url or ex["url"], res.text(), fields))
        if len(out) == 1:
            ctx.log.warning("learning from one example page: a second one rules out most mistakes")
        return out

    def run(self, ctx):
        inp = ctx.input
        crawler = ctx.crawler()
        try:
            recipe, source = self._recipe(ctx, crawler)
        except LearnError as e:
            raise ValueError("cannot learn from these examples: " + "; ".join(e.problems[:5])) from None
        ctx.set_value("RECIPE", recipe)
        names = list(recipe["fields"])
        count = ctx.counts(pages=0, stored=0, empty=0, conflicts=0, filled=dict.fromkeys(names, 0), sample=0, held={})
        sample = []                             # of the pages this part of the run has read

        def on_page(res, req, doc):
            if doc is None:
                if res.failure:
                    ctx.record_failure(req["url"], res.failure)
                return
            url, html = (res.final_url or req["url"]).partition("#")[0], res.text()
            count.add(pages=1)
            try:
                got = extract(recipe, html, url, inp["minSignals"])
            except Exception as e:  # noqa: BLE001 - one page that trips the reader costs that page
                ctx.record_failure(url, f"the page could not be read: {type(e).__name__}: {e}")
                return
            found = [n for n in names if got["fields"][n] is not None]
            count.add(filled=dict.fromkeys(found, 1), empty=not found,
                      conflicts=sum(r.startswith("signals disagree") for r in got["issues"].values()))
            if found and count["sample"] < DRIFT_SAMPLE and sum(len(h) for _, h, _ in sample) + len(html) <= DRIFT_CHARS:
                sample.append((url, html, got))
                count.add(sample=1, held=holds(recipe, url, html, got))
            if not found:
                if not inp["keepEmpty"]:
                    return
            if ctx.redact:
                for n in found:
                    value = got["fields"][n]
                    if isinstance(value, str) and ctx.redact_text(value) != value:
                        got["issues"][n] = "masked as personal data (redactPii)"
            count.add(stored=ctx.push_data({"url": url, **got}))
            say()

        def say():
            ctx.set_status_message(f"{count['stored']} records from {count['pages']} pages")

        try:
            crawler.crawl(inp["startUrls"], on_page, max_pages=inp["maxPages"], max_depth=inp["maxDepth"],
                          include=inp["includeGlobs"] or None, exclude=inp["excludeGlobs"] or None)
            if count["stored"]:
                say()                       # also when a resumed run had nothing left to do
        finally:
            summary = {"pages": count["pages"], "stored": count["stored"], "empty": count["empty"], "recipe": source,
                       "filled": count["filled"], "conflicts": count["conflicts"]}
            if count["sample"]:
                summary["signals"] = drift(recipe, count["sample"], count["held"])
                weak = {n: [f for f, share in s["signals"].items() if f != "place" and share < WEAK]
                        for n, s in summary["signals"].items() if s["filled"]}
                summary["weakSignals"] = weak = {n: f for n, f in weak.items() if f}
                if weak:
                    ctx.log.warning("the site has changed since the recipe was learned: " + "; ".join(
                        f"{n} no longer found by {', '.join(f)}" for n, f in weak.items()))
                    fresh = repair(recipe, sample)
                    if fresh is not None:
                        ctx.set_value("RECIPE_PROPOSED", fresh)
                        ctx.log.info("a recipe learned again from the pages read is in RECIPE_PROPOSED; "
                                     "it is used only when you pass it as `recipe`")
            ctx.set_value("OUTPUT", summary)
