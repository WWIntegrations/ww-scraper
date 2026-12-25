# Fields by example

The `extract` actor reads any fields from any site. You copy the values you see on one or two
pages; it finds where they live and reads the same fields from the other pages. There are no
selectors to write and no model is called. When the page does not support an answer, the field is
null and the reason is stored next to it.

```bash
ww-scraper run extract --input '{
  "startUrls": ["https://shop.example/p/3", "https://shop.example/p/4"],
  "examples": [
    {"url": "https://shop.example/p/1", "fields": {"name": "Oak Lamp", "price": 49.99}},
    {"url": "https://shop.example/p/2", "fields": {"name": "Steel Chair", "price": 120}}],
  "recipeName": "shop"}'

# later: the name of the recipe is enough
ww-scraper run extract --input '{"startUrls": ["https://shop.example/p/5"], "recipeName": "shop"}'
```

- Copy each value as the page shows it. A JSON number (`49.99`) asks for a number back, and the
  page may write it as `49,99 zł`.
- Give two example pages whenever you can. The second one removes most of the places that hold
  the right value only by chance.
- `null` in an example says that this page does not have the field.
- A value that is not on the page as the server sends it ends the run, with the name of the field, the value and the page.
  When scripts put it there, add `"render": true`.
- `maxDepth` above 0 follows links on the same site; `includeGlobs` and `excludeGlobs` narrow them.

## How a value is found

The learner records every independent way that leads to the value on the examples. Ways of one
kind form a family, because two class names on one element are one piece of evidence, not two.

| Family | What it follows |
|---|---|
| `data` | JSON-LD, microdata, `og:` / `product:` / `article:` meta |
| `name` | class, id, `itemprop`, `rel` and test attributes, alone or inside a named ancestor |
| `label` | the text in front of the value: `Price:`, a `<dt>`, a `<th>` |
| `heading` | the page's only `<h1>` |
| `title` | `<title>` around a fixed prefix or suffix |
| `place` | the position in the document: it may confirm a value, never give one |

On a new page all of them are followed and compared:

1. The families agree: the value is returned.
2. Two or more agree against one: the value is returned, and `evidence.disagreed` names the other.
3. One against one: null. `issues` quotes both, for example
   `signals disagree: data says '4477.69'; name says '2 859,92 zł'`.
4. One family alone, at another place than in the examples: null when the page has data of the learned
   type without this field, or when it is a class name whose label is gone. So a product without a price
   does not get the price of the related product beside it.
5. Fewer than half of the fields are found: the page is not of the kind that was learned, and
   every field is null.

`minSignals: 2` asks for two agreeing families every time: fewer values, surer ones. A `<title>`
that only rewords the value ("Women's Tree Runner" for "Women's Tree Runners") neither confirms
nor contradicts it.

Every item has `fields`, `issues` (field to reason) and `evidence` (field to the families that
agreed, the text as shown and the place it was read from).

## When the site changes

The recipe is plain JSON, stored as `RECIPE` with the run. After a run, `OUTPUT.signals` says how
often each way still led to the value. A way that worked on fewer than half of the pages is
reported in `OUTPUT.weakSignals`: the site has changed, and the other ways are carrying the field.
The run then learns the recipe again from the pages it has just read and stores the result as
`RECIPE_PROPOSED`. It is used only when you pass it as `recipe`; nothing replaces a recipe by itself.

## Measured

Scripts, rules fixed in advance and raw counts: [`bench/learn`](../bench/learn/README.md). A
value counts as right, **wrong** (not what the page shows for that field) or **missing** (null
where the page has one). Wrong and missing are never added up, because a wrong value in a dataset
looks like a right one.

## Limits

- One record per page. A listing with many records on one page is not covered; use the `product-catalog`
  or `structured-data` actor, or crawl the detail pages.
- Two sources that carry the same wrong value agree with each other. The check compares what the page
  says in different places; it cannot know that all of them are wrong.
- A value that only scripts write needs `render`.
- A label is matched by its text, so a recipe learned on one language version of a site may lose
  that way on another.
- At most 40 fields and 10 example pages, and for each field of an example at most 20,000 ways to its value are tried. On 91
  pages of live shops the most were 7,746.
