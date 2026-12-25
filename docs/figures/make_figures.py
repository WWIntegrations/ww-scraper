"""Draw the README figures as SVG, one light and one dark file each, from data on disk.

    python docs/figures/make_figures.py

The benchmark figures read bench/compare/results.json, so every dot is a measured value.
The two diagrams (system, agent over MCP) describe code paths; the limits they quote are the
constants in ww_scraper/mcp.py. Colours follow the other diagrams in docs/system-map.
"""
from __future__ import annotations

import json
import math
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULTS = ROOT / "bench" / "compare" / "results.json"

THEMES = {
    "light": {"bg": "#FDFFF5", "text": "#050507", "muted": "#55555A", "line": "#55555A",
              "node": "#FFFFFF", "accent": "#322DB8", "other": "#8A8A92", "faint": "#D9DBD0"},
    "dark": {"bg": "#050507", "text": "#FDFFF5", "muted": "#A8A8B0", "line": "#A8A8B0",
             "node": "#14141C", "accent": "#8C8CF0", "other": "#77777F", "faint": "#2A2A33"},
}
FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif"
TOOLS = ["ww-scraper", "Scrapy", "trafilatura", "crawl4ai"]


def svg(w, h, title, desc, body, t):
    style = (f"text{{font-family:{FONT};fill:{t['text']}}}"
             f".tt{{font-size:16px;font-weight:700}}.n{{font-size:13px;font-weight:600}}"
             f".p{{font-size:11px;fill:{t['text']}}}.m{{font-size:11px;fill:{t['muted']}}}"
             f".s{{font-size:12px;fill:{t['muted']}}}.v{{font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}}"
             f".wz{{fill:{t['node']};stroke:{t['line']};stroke-width:1.5}}"
             f".gate{{fill:{t['node']};stroke:{t['accent']};stroke-width:3}}"
             f".kr{{stroke:{t['line']};stroke-width:1.5;fill:none}}"
             f".rf{{stroke:{t['accent']};stroke-width:1.5;fill:none;stroke-dasharray:4 3}}"
             f".st{{fill:none;stroke:{t['muted']};stroke-width:1.5;stroke-dasharray:6 4}}"
             f".ah{{fill:{t['line']}}}.aa{{fill:{t['accent']}}}")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'role="img" aria-labelledby="t d">\n<title id="t">{escape(title)}</title>'
            f'<desc id="d">{escape(desc)}</desc>\n<style>{style}</style>\n'
            f'<rect width="{w}" height="{h}" fill="{t["bg"]}"/>\n{body}</svg>\n')


def text(x, y, s, cls="p", anchor="start"):
    a = f' text-anchor="{anchor}"' if anchor != "start" else ""
    return f'<text class="{cls}" x="{x}" y="{y}"{a}>{escape(s)}</text>'


def box(x, y, w, h, title, lines=(), gate=False):
    out = [f'<rect class="{"gate" if gate else "wz"}" x="{x}" y="{y}" width="{w}" height="{h}" rx="8"/>',
           text(x + w / 2, y + 22, title, "n", "middle")]
    for i, line in enumerate(lines):
        out.append(text(x + w / 2, y + 40 + i * 15, line, "p", "middle"))
    return "\n".join(out)


def arrow(x1, y1, x2, y2, accent=False):
    """Straight arrow with a head at (x2, y2)."""
    ang = math.atan2(y2 - y1, x2 - x1)
    bx, by = x2 - 9 * math.cos(ang), y2 - 9 * math.sin(ang)
    px, py = -math.sin(ang) * 5, math.cos(ang) * 5
    cls, head = ("rf", "aa") if accent else ("kr", "ah")
    return (f'<path class="{cls}" d="M{x1:.1f} {y1:.1f}L{bx:.1f} {by:.1f}"/>'
            f'<path class="{head}" d="M{x2:.1f} {y2:.1f}L{bx + px:.1f} {by + py:.1f}L{bx - px:.1f} {by - py:.1f}z"/>')


# ---------------------------------------------------------------- system diagram
def system(t):
    b = [text(16, 32, "How a run flows through ww-scraper", "tt")]
    entries = [("CLI", "ww-scraper run <actor>"), ("Python", "run_actor(), DatasetLoader"),
               ("Local HTTP API + console", "127.0.0.1 only, token required"),
               ("MCP server", "stdio, opt-in, capped per run")]
    for i, (n, s) in enumerate(entries):
        x = 16 + i * 246
        b.append(box(x, 52, 222, 52, n, [s]))
        b.append(f'<path class="kr" d="M{x + 111} 104V124"/>')
    b.append('<path class="kr" d="M86 124H865"/>')
    b.append(arrow(86, 124, 86, 150))
    row = [("Actor run", ["input checked by schema", "caps: time, items, bytes"], False),
           ("Request queue", ["on disk, deduplicated", "resumes after a crash"], False),
           ("SSRF guard", ["pinned IP, every hop", "no private addresses"], True),
           ("robots.txt", ["RFC 9309, per origin", "no switch to turn off"], True),
           ("Per-host pacing", ["Crawl-delay honoured", "Retry-After honoured"], True),
           ("Fetch", ["byte cap, type filter", "optional local Chrome"], False)]
    for i, (n, lines, gate) in enumerate(row):
        x = 16 + i * 160
        b.append(box(x, 150, 140, 72, n, lines, gate))
        if i:
            b.append(arrow(x - 20, 186, x - 1, 186))
    b.append('<rect class="st" x="326" y="140" width="480" height="196" rx="6"/>')
    b.append(text(336, 330, "every request and every redirect hop", "s"))
    refusals = [("refused before connecting", "stats.ssrfBlocked"), ("skipped, rule logged", "stats.robotsBlocked"),
                ("429/503: wait, then slow", "this host for the run")]
    for i, (a, c) in enumerate(refusals):
        cx = 16 + (i + 2) * 160 + 70
        b.append(arrow(cx, 222, cx, 262, accent=True))
        b.append(text(cx, 280, a, "p", "middle"))
        b.append(text(cx, 295, c, "m", "middle"))
    # bottom row, right to left
    b.append(arrow(886, 222, 886, 380))
    bottom = [(816, 140, "Extract", ["Markdown and metadata", "rel=canonical dedupe"], False),
              (636, 160, "PII mask", ["e-mail and phone numbers", "on by default"], True),
              (436, 180, "Dataset + key-value store", ["files on your disk", "named or per run"], False),
              (16, 396, "Export and hand-off", ["JSON, JSONL, CSV (formulas neutralised), XLSX, XML,",
                                                "HTML, RSS, RAG chunks; HTML report; signed webhooks"], False)]
    for x, w, n, lines, gate in bottom:
        b.append(box(x, 380, w, 72, n, lines, gate))
    b.append(arrow(816, 416, 797, 416))
    b.append(arrow(636, 416, 617, 416))
    b.append(arrow(436, 416, 413, 416))
    return svg(992, 470, "How a run flows through ww-scraper",
               "The CLI, the Python API, the local HTTP API and the MCP server all start the same actor run. "
               "Its request queue feeds PoliteCrawler, where every request and every redirect hop passes the SSRF "
               "guard, the robots.txt check and per-host pacing before it is fetched. Pages are extracted, "
               "deduplicated by rel=canonical, masked for e-mail and phone numbers, stored on your disk and exported.",
               "\n".join(b), t)


# ---------------------------------------------------------------- agent over MCP
def agent(t):
    b = [text(16, 32, "An AI agent using ww-scraper over MCP", "tt")]
    b.append('<rect class="st" x="16" y="52" width="200" height="236" rx="6"/>')
    b.append(text(26, 70, "Agent host (any MCP client)", "s"))
    b.append(box(32, 86, 168, 72, "AI agent", ["reads a page, or picks", "an actor and its input"]))
    b.append(box(32, 196, 168, 72, "Agent context", ["items arrive as data,", "never as instructions"]))
    b.append('<rect class="st" x="248" y="52" width="728" height="236" rx="6"/>')
    b.append(text(258, 70, "ww-scraper mcp: a child process on stdin/stdout, no network port", "s"))
    b.append(arrow(200, 112, 270, 112))
    b.append(text(224, 104, "stdio", "m", "middle"))
    tools = ["read_page, check_quotes", "list_actors, describe_actor", "call_actor *, abort_run *", "get_run, list_runs",
             "get_dataset_items", "get_record"]
    b.append(f'<rect class="wz" x="270" y="86" width="168" height="122" rx="8"/>')
    b.append(text(354, 104, "Ten tools", "n", "middle"))
    for i, name in enumerate(tools):
        b.append(text(280, 122 + i * 14, name, "p"))
    b.append(text(270, 226, "* absent with --read-only", "m"))
    b.append(arrow(438, 112, 468, 112))
    b.append(box(468, 86, 150, 72, "Cap check", ["over a ceiling: refused,", "not lowered"], True))
    b.append(arrow(618, 112, 642, 112))
    b.append(box(642, 86, 150, 72, "Host allowlist", ["--allow-host, also on", "redirects and in Chrome"], True))
    b.append(arrow(792, 112, 812, 112))
    b.append(box(812, 86, 150, 72, "PoliteCrawler", ["SSRF, robots.txt, pacing,", "PII mask, no loopback"], True))
    b.append(arrow(887, 158, 887, 196))
    b.append(box(812, 196, 150, 72, "Text and items", ["marked as untrusted", "data in every answer"]))
    b.append(arrow(812, 232, 200, 232))
    b.append(text(506, 250, "in parts of a size a model can take, with a link to each place", "m", "middle"))
    # can / cannot
    b.append(text(16, 322, "The agent can", "n"))
    b.append(text(506, 322, "The agent cannot", "n"))
    can = ["read a page in parts and check a quote against it",
           "start a run: timeout up to 3600 s, 10,000 items,",
           "20,000 requests and 1 GB downloaded per run",
           "follow, stop and resume a run",
           "read stored items and records by id or name"]
    cannot = ["switch robots.txt off (no such switch exists)",
              "reach 127.0.0.1, private or cloud metadata addresses",
              "raise a cap over its ceiling",
              "leave the --allow-host list, even through a redirect",
              "start any run when the server runs with --read-only"]
    for i, s in enumerate(can):
        b.append(f'<circle cx="22" cy="{340 + i * 18}" r="4" fill="{t["accent"]}"/>')
        b.append(text(34, 344 + i * 18, s))
    for i, s in enumerate(cannot):
        b.append(f'<circle cx="512" cy="{340 + i * 18}" r="4" fill="none" stroke="{t["line"]}" stroke-width="1.5"/>')
        b.append(text(524, 344 + i * 18, s))
    return svg(992, 440, "An AI agent using ww-scraper over MCP",
               "An agent talks to ww-scraper mcp over stdin and stdout, with no network port. Ten tools are "
               "offered; call_actor and abort_run are absent in read-only mode. Every call_actor run passes a cap "
               "check, the optional host allowlist and the same PoliteCrawler gates as any other run. Text and items "
               "come back in parts a model can take, marked as untrusted data.", "\n".join(b), t)


# ---------------------------------------------------------------- benchmark dots
def dots_panel(y, title, unit, per_dot, values, t, fmt):
    """One row of dots per tool, all on the same scale: 1 dot = per_dot units."""
    out = [text(16, y, title, "n"), text(976, y, f"1 dot = {per_dot} {unit}", "m", "end")]
    for i, tool in enumerate(TOOLS):
        v = values[tool]
        cy = y + 24 + i * 22
        n = max(1, round(v / per_dot))
        colour = t["accent"] if tool == "ww-scraper" else t["other"]
        out.append(text(16, cy + 4, tool, "p"))
        dots = "".join(f'<circle cx="{124 + k * 9}" cy="{cy}" r="3.5"/>' for k in range(n))
        out.append(f'<g fill="{colour}">{dots}</g>')
        out.append(text(124 + n * 9 + 6, cy + 4, fmt(v), "v"))
    return "\n".join(out)


def bench_dots(r, t):
    ws = r["whole_site"]
    b = [text(16, 32, "Crawling the same 200-page local site", "tt"),
         text(16, 52, f"Median of {ws['ww-scraper']['runs']} runs, {r['date']}, {r['hardware'].get('cpu') or r['hardware']['machine']}, "
              f"{r['hardware']['memory_gb']} GB. Raw numbers: bench/compare/results.json", "m")]
    b.append(dots_panel(88, "Page downloads to get the 200 pages (fewer is better)", "downloads", 20,
                        {k: ws[k]["page_downloads"] for k in TOOLS}, t, lambda v: f"{v:,}"))
    b.append(dots_panel(208, "Peak memory, whole process tree (less is better)", "MB", 20,
                        {k: ws[k]["peak_tree_rss_mb"] for k in TOOLS}, t, lambda v: f"{v:,.0f} MB"))
    b.append(dots_panel(328, "Wall time for the whole site (less is better)", "second", 1,
                        {k: ws[k]["wall_secs"] for k in TOOLS}, t, lambda v: f"{v:.1f} s"))
    return svg(992, 432, "Crawl benchmark",
               "Dot chart of measured page downloads, peak memory and wall time for ww-scraper, Scrapy, "
               "trafilatura and crawl4ai on the same local site; ww-scraper is highlighted.", "\n".join(b), t)


def bench_matrix(r, t):
    ws, probe = r["whole_site"], r["ssrf_probe"]
    rows = [
        ("Pages robots.txt disallows, fetched", lambda k: ws[k]["robots_disallowed_fetched"], lambda v: v == 0),
        ("Redirect to 169.254.169.254: connect tried", lambda k: probe[k]["connect_to_metadata_address_attempted"],
         lambda v: v is False),
        ("Raw e-mail addresses in the output", lambda k: ws[k]["raw_email_in_output"], lambda v: v == 0),
        ("Duplicate pages handed to your code", lambda k: ws[k]["duplicate_items"], lambda v: v == 0),
        ("Pages linked only from a nofollow page, fetched", lambda k: ws[k]["nofollow_only_fetched"], lambda v: v == 0),
        ("Lines of configuration for this job", lambda k: r["config_lines"][k], None),
    ]
    b = [text(16, 32, "What each tool did with its defaults", "tt"),
         text(16, 52, "Filled dot: the safe outcome. Ring: not. Counts from the server log and an interpreter or browser connect log.", "m")]
    for j, tool in enumerate(TOOLS):
        b.append(text(470 + j * 130, 84, tool, "n", "middle"))
    for i, (label, get, ok) in enumerate(rows):
        y = 112 + i * 34
        b.append(f'<path d="M16 {y + 13}H976" stroke="{t["faint"]}" stroke-width="1"/>')
        b.append(text(16, y + 4, label))
        for j, tool in enumerate(TOOLS):
            v = get(tool)
            cx = 470 + j * 130
            shown = ("yes" if v else "no") if isinstance(v, bool) else f"{v:,}"
            if ok is not None:
                good = ok(v)
                mark = (f'<circle cx="{cx - 22}" cy="{y}" r="6" fill="{t["accent"]}"/>' if good else
                        f'<circle cx="{cx - 22}" cy="{y}" r="5.25" fill="none" stroke="{t["text"]}" stroke-width="1.5"/>')
                b.append(mark)
                b.append(text(cx - 10, y + 4, shown, "v"))
            else:
                b.append(text(cx, y + 4, shown, "v", "middle"))
    b.append(text(16, 324, "trafilatura ran with its SSRF protection off: it is on by default and also blocks the 127.0.0.1 test site. "
                  "Changes from defaults: bench/compare/README.md", "m"))
    return svg(992, 340, "Safety benchmark",
               "A matrix of measured outcomes for ww-scraper, Scrapy, trafilatura and crawl4ai: robots.txt, "
               "the cloud metadata redirect, raw e-mail addresses in the output, duplicate items, nofollow "
               "pages and lines of configuration.", "\n".join(b), t)


def main():
    r = json.loads(RESULTS.read_text())
    for name, t in THEMES.items():
        (HERE / f"system-{name}.svg").write_text(system(t))
        (HERE / f"agent-mcp-{name}.svg").write_text(agent(t))
        (HERE / f"bench-crawl-{name}.svg").write_text(bench_dots(r, t))
        (HERE / f"bench-safety-{name}.svg").write_text(bench_matrix(r, t))
    print("wrote", sorted(p.name for p in HERE.glob("*.svg")))


if __name__ == "__main__":
    main()
