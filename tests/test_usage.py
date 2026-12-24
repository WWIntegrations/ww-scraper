"""Usage signals: parsing, precedence, and the gate that keeps excluded pages out of a run."""
import json
import time

import pytest

from ww_scraper.actor import InputError, run_actor
from ww_scraper.crawler import decode_body
from ww_scraper.robots import RobotsRules
from ww_scraper.usage import (content_signal, content_usage, decide, link_header_licenses, match_tdmrep,
                              parse_dictionary, parse_tdmrep, refusal, robots_directives)

URL = "https://a.test/blog/post"


def says(**kw):
    d = decide(kw.pop("url", URL), **kw)
    return {c: d.verdict(c) for c in ("train-ai", "ai-use", "search", "tdm")}


# --- Content-Usage (structured field dictionary) ---

@pytest.mark.parametrize("text,want", [
    ("train-ai=n", {"train-ai": "disallowed"}),
    ("train-ai=y, search=n", {"train-ai": "allowed", "search": "disallowed"}),
    ("train-ai=y, train-ai=n", {"train-ai": "disallowed"}),            # the last value of a key counts
    ("train-ai=n, train-ai=y", {"train-ai": "allowed"}),
    ("train-ai;allow=n, train-ai=y", {"train-ai": "allowed"}),
    ("train-ai=n;reason=\"a, b\", search=y", {"train-ai": "disallowed", "search": "allowed"}),
    ("train-ai", {}), ("train-ai=?0", {}), ("train-ai=\"n\"", {}), ("train-ai=N", {}), ("train-ai=no", {}),
    ("Train-AI=n", {}),                                                # labels are lower case
    ("train-ai=n,", {}), ("train-ai=n search=y", {}), ("=n", {}), ("train-ai=(n y), search=y", {"search": "allowed"}),
    ("other=1.5, x=:aGk=:, d=@12, train-ai=n", {"train-ai": "disallowed"}),
    ("", {}), ("train-ai=n, \u00e9=1", {}),
])
def test_content_usage(text, want):
    assert content_usage(text) == want


def test_dictionary_parser_is_linear_on_hostile_input():
    t0 = time.monotonic()
    for bad in ("a=(" + "x " * 50_000, "a;" * 50_000, "a=" + '"' + "\\" * 100_000, " \t" * 100_000 + "x"):
        with pytest.raises(ValueError):
            parse_dictionary(bad + "\x00")
    assert time.monotonic() - t0 < 2


def test_content_signal():
    assert content_signal("ai-train=yes, search=yes, ai-input=no") == {
        "train-ai": "allowed", "search": "allowed", "ai-use": "disallowed"}
    assert content_signal("ai-train=no, ai-train=yes") == {"train-ai": "disallowed"}
    assert content_signal("ai-train=maybe, foo=no, ai-input") == {}


# --- robots.txt ---

def test_robots_rules_with_paths_the_longest_wins_and_equal_paths_combine():
    r = RobotsRules("User-agent: *\nContent-Usage: train-ai=n\nContent-Usage: /open/ train-ai=y\n"
                    "Content-Usage: /both/ train-ai=y\nContent-Usage: /both/ train-ai=n\nAllow: /")
    assert says(rules=r)["train-ai"] == "disallowed"
    assert says(rules=r, url="https://a.test/open/x")["train-ai"] == "allowed"
    assert says(rules=r, url="https://a.test/both/x")["train-ai"] == "disallowed"
    assert says(rules=r)["search"] == "unknown"


def test_robots_signals_belong_to_their_group_and_never_change_fetching():
    r = RobotsRules("User-agent: other\nContent-Usage: train-ai=n\n\nUser-agent: *\nDisallow: /private/\n"
                    "Content-Signal: ai-train=no\nLicense: /license.xml")
    assert says(rules=r)["train-ai"] == "disallowed"
    assert r.can_fetch("ww-scraper", URL) and not r.can_fetch("ww-scraper", "https://a.test/private/x")
    own = RobotsRules("User-agent: ww-scraper\nAllow: /\n\nUser-agent: *\nContent-Signal: ai-train=no")
    assert says(rules=own)["train-ai"] == "unknown"        # only the group that applies to us
    d = decide(URL, rules=r)
    assert d.licenses == [{"url": "https://a.test/license.xml", "source": "robots.txt", "rsl": True}]


def test_signals_filed_under_another_crawler_are_noted_not_applied():
    d = decide(URL, rules=RobotsRules("User-agent: *\nAllow: /\n\nUser-agent: cohere-ai\nAllow: /\n\n"
                                      "Content-Signal: ai-train=yes, search=yes"))
    assert d.verdict("train-ai") == "unknown" and "cohere-ai" in d.notes[0]


@pytest.mark.parametrize("line", ["Content-Usage: train-ai=n", "Content-Signal: ai-train=no", "Crawl-delay: 3", "Sitemap: https://a.test/s"])
def test_only_rules_end_a_list_of_crawlers(line):
    """RFC 9309, 2.2.4: other lines must not interfere with the groups, so the Disallow is said to both, as Google reads it."""
    r = RobotsRules(f"User-agent: a\n{line}\nUser-agent: b\nDisallow: /")
    assert not r.can_fetch("a", URL) and not r.can_fetch("b", URL)
    r = RobotsRules(f"User-agent: a\n{line}\nAllow: /\nUser-agent: b\nDisallow: /")
    assert r.can_fetch("a", URL) and not r.can_fetch("b", URL)


def test_named_ai_crawler_groups_deny_their_purpose_and_never_permit():
    r = RobotsRules("User-agent: GPTBot\nUser-agent: CCBot\nDisallow: /blog/\n\nUser-agent: ClaudeBot\nAllow: /")
    assert says(rules=r) == {"train-ai": "disallowed", "ai-use": "unknown", "search": "unknown", "tdm": "unknown"}
    assert says(rules=r, url="https://a.test/shop")["train-ai"] == "unknown"
    # `User-agent: * / Disallow: /` is a fetch rule, not a statement about training
    assert says(rules=RobotsRules("User-agent: *\nDisallow: /"))["train-ai"] == "unknown"


# --- TDMRep ---

def test_tdmrep_first_match_in_order_wins():
    rules = parse_tdmrep(json.dumps([
        {"location": "/blog/open$", "tdm-reservation": 0},
        {"location": "/blog/*", "tdm-reservation": 1, "tdm-policy": "https://a.test/policy.json"},
        {"location": "/", "tdm-reservation": 0}, {"location": "/x", "tdm-reservation": 7}, {"nope": 1}]))
    assert len(rules) == 3
    assert match_tdmrep(rules, "https://a.test/blog/open")[1] == 0
    assert match_tdmrep(rules, "https://a.test/blog/open/more")[1] == 1
    assert says(tdmrep=rules) == {"train-ai": "disallowed", "ai-use": "disallowed", "search": "unknown",
                                  "tdm": "disallowed"}
    assert says(tdmrep=rules, url="https://a.test/about") == {
        "train-ai": "unknown", "ai-use": "unknown", "search": "unknown", "tdm": "allowed"}
    assert parse_tdmrep("<html>") is None and parse_tdmrep('{"location": "/"}') is None


def test_tdmrep_more_specific_places_win():
    rules = parse_tdmrep('[{"location": "/", "tdm-reservation": 1}]')
    meta = '<head><meta name="TDM-Reservation" content="1"></head>'
    assert says(tdmrep=rules, headers={"tdm-reservation": "0"})["tdm"] == "allowed"
    assert says(tdmrep=rules, headers={"tdm-reservation": "0"}, html=meta)["tdm"] == "disallowed"
    assert says(tdmrep=rules, headers={"tdm-reservation": "yes"})["tdm"] == "disallowed"   # unset, no reset


# --- page and headers ---

def test_robots_directives_are_tokens_and_can_address_one_bot():
    assert "none" not in robots_directives("max-image-preview:none, max-snippet:-1")
    assert "noindex" in robots_directives("noindex, nofollow")
    assert robots_directives(["googlebot: noindex, nofollow", "noarchive"]) == {"noarchive"}
    assert "noai" in robots_directives("ww-scraper: noai")
    assert robots_directives("unavailable_after: 25 Jun 2027 15:00:00 PST, noindex") >= {"noindex"}
    assert robots_directives("NOINDEX; NOFOLLOW") == {"noindex", "nofollow"}


def test_noai_and_conflicts_the_denial_wins():
    assert says(robots_tags=["noai"])["ai-use"] == "disallowed"
    d = decide(URL, headers={"content-usage": "train-ai=y"}, html='<meta name="robots" content="noai">')
    assert d.verdict("train-ai") == "disallowed" and d.verdict("search") == "unknown"
    assert "noai in meta" in refusal(d, "ai-train")


def test_signals_in_the_body_or_a_comment_are_not_read():
    html = "<head><!-- <meta name='robots' content='noai'> --></head><body><meta name='robots' content='noai'>"
    assert says(html=html)["train-ai"] == "unknown"


def test_a_render_cannot_remove_a_signal_the_server_sent():
    d = decide(URL, html="<head></head>", raw_html='<head><meta name="tdm-reservation" content="1"></head>')
    assert d.verdict("tdm") == "disallowed"


def test_licence_links_are_recorded_and_permit_nothing():
    links = link_header_licenses('</l.xml>; rel="license"; type="application/rsl+xml", </x>; rel=next')
    assert links == [("/l.xml", "application/rsl+xml")]
    d = decide(URL, headers={"link": '</l.xml>; rel="license"; type="application/rsl+xml"'},
               html='<head><link rel="license" href="javascript:x"><link rel="license" href="/cc"></head>')
    assert [x["url"] for x in d.licenses] == ["https://a.test/l.xml", "https://a.test/cc"]
    assert d.verdict("train-ai") == "unknown"


def test_a_flood_of_statements_cannot_hide_a_denial():
    lines = "\n".join("Content-Usage: /blog/ train-ai=y" for _ in range(200))
    r = RobotsRules(f"User-agent: *\n{lines}\nContent-Usage: /blog/ train-ai=n")
    assert says(rules=r)["train-ai"] == "disallowed"


def test_a_denial_past_the_evidence_cap_survives_later_denials():
    r = RobotsRules("User-agent: *\n" + "Content-Usage: /blog/ search=y\n" * 60
                    + "Content-Usage: /blog/ search=n\nUser-agent: CCBot\nDisallow: /")
    d = decide(URL, rules=r, headers={"tdm-reservation": "1"}, robots_tags=["noai"])
    assert [d.verdict(c) for c in ("train-ai", "ai-use", "search", "tdm")] == ["disallowed"] * 4
    assert all(d.because(c, "disallowed") for c in ("train-ai", "ai-use", "search", "tdm"))
    assert len(d.evidence) <= 48


def test_a_broken_location_does_not_stop_the_others():
    rules = parse_tdmrep('[{"location": "/\\ud800", "tdm-reservation": 1}, {"location": "/", "tdm-reservation": 1}]')
    assert match_tdmrep(rules, URL)[1] == 1


@pytest.mark.parametrize("purpose", ["ai-train", None])
def test_signals_that_cannot_be_read_cost_the_page_not_the_run(site, storage, monkeypatch, purpose):
    from ww_scraper import crawler
    real = crawler.decide

    def trips(url, **kw):
        if url.endswith("/about"):
            raise ValueError("hostile text")
        return real(url, **kw)
    monkeypatch.setattr(crawler, "decide", trips)
    rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/"], "minIntervalSecs": 0}, storage,
                    allow_loopback=True, options={"purpose": purpose} if purpose else None)
    urls = {i["url"].rsplit("/", 1)[-1] for i in storage.dataset(rec["id"]).items()}
    assert rec["status"] == "SUCCEEDED" and rec["itemCount"] >= 2
    assert ("about" in urls) == (purpose is None)       # unread is never a permission
    if purpose:
        assert "could not be read" in json.dumps(storage.kv(rec["id"]).get("EXCLUDED"))


def test_strict_mode_reads_silence_as_no():
    d = decide(URL)
    assert refusal(d, "ai-train") == ""
    assert "no signal permits" in refusal(d, "ai-train", require_signal=True)
    assert refusal(decide(URL, headers={"content-usage": "train-ai=y"}), "ai-train", True) == ""


# --- charset ---

@pytest.mark.parametrize("body,ctype,want", [
    ("<meta charset='windows-1250'>Za\u017c\u00f3\u0142\u0107".encode("cp1250"), "text/html", "Za\u017c\u00f3\u0142\u0107"),
    (b'<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-2">' + "\u0142\u00f3d\u017a".encode("iso8859-2"), "", "\u0142\u00f3d\u017a"),
    ("\u017c".encode("utf-8"), "text/html; charset=utf-8", "\u017c"),
    ("<meta charset=windows-1250>\u017c".encode("utf-8"), "text/html; charset=UTF-8", "\u017c"),   # header first
    ("\ufeff\u017c".encode("utf-8"), "text/html; charset=windows-1250", "\u017c"),                 # BOM before both
    (b"\x80 5", "text/html; charset=iso-8859-1", "\u20ac 5"),                                        # as browsers read it
    ("\u017c".encode("utf-8"), "text/html; charset=nonsense", "\u017c"),
    ("\u017c".encode("utf-8"), "text/html; charset=zlib", "\u017c"),
    ("\u017c".encode("utf-8"), "text/html; charset=punycode", "\u017c"),
    ("\\u0041\u017c".encode("utf-8"), "text/html; charset=unicode_escape", "\\u0041\u017c"),
    ("\u017c".encode("utf-8"), "text/html; charset=utf-7", "\u017c"),
    ("\u65e5\u672c".encode("shift_jis"), "text/html; charset=Shift_JIS", "\u65e5\u672c"),
    ("\u0436".encode("koi8-r"), "text/html; charset=koi8-r", "\u0436"),
    ("<meta charset=utf-16>\u017c".encode("utf-8"), "", "\u017c"),
])
def test_charset(body, ctype, want):
    assert decode_body(body, ctype).endswith(want)


# --- the gate, end to end ---

PAGE = "<html><head><title>T</title>{head}</head><body><main><p>SECRET-BODY {text}</p><a href='{link}'>n</a></main></body></html>"


def page(head="", text="words", link="/signals/b", headers=None):
    return PAGE.format(head=head, text=text, link=link), headers, None


def crawl(site, storage, options, start="/signals/a", **inp):
    return run_actor("website-content-crawler", dict({"startUrls": [site.base + start], "minIntervalSecs": 0}, **inp),
                     storage, allow_loopback=True, options=options)


def test_gate_drops_the_body_follows_links_and_lists_the_page(site, storage):
    site.signals = {"/signals/a": page(headers={"Content-Usage": "train-ai=n"}), "/signals/b": page(text="fine")}
    rec = crawl(site, storage, {"purpose": "ai-train"})
    items = list(storage.dataset(rec["id"]).iter_items())
    assert rec["status"] == "SUCCEEDED" and [i["finalUrl"] for i in items] == [site.base + "/signals/b"]
    assert items[0]["usage"]["train-ai"] == "unknown"
    out = storage.kv(rec["id"]).get("EXCLUDED")
    assert [e["url"] for e in out] == [site.base + "/signals/a"]
    assert "Content-Usage" not in out[0]["reason"] and "content-usage in HTTP header: train-ai=n" in out[0]["reason"]
    assert rec["stats"]["usageExcluded"] == 1 and rec["stats"]["usageUnknown"] == 1 and rec["stats"]["failed"] == 0
    assert storage.kv(rec["id"]).get("FAILED_REQUESTS") is None


def test_other_purposes_and_no_purpose_store_the_page(site, storage):
    site.signals = {"/signals/a": page(headers={"Content-Usage": "train-ai=n"})}
    for options in ({"purpose": "search"}, None):
        rec = crawl(site, storage, options, maxDepth=0)
        assert rec["itemCount"] == 1
        item = next(iter(storage.dataset(rec["id"]).iter_items()))
        assert item["usage"]["train-ai"] == "disallowed"
    assert site.hits.count("/.well-known/tdmrep.json") == 1      # asked for only when a purpose is set


def test_require_signal_and_all_excluded_run_says_so(site, storage):
    site.signals = {"/signals/a": page(link="/signals/none")}
    rec = crawl(site, storage, {"purpose": "ai-input", "requireSignal": True}, maxDepth=0)
    assert rec["itemCount"] == 0 and rec["status"] == "SUCCEEDED"
    assert "1 left out by usage signals" in rec["statusMessage"]


def test_tdmrep_file_gates_and_a_broken_one_is_unknown_not_allowed(site, storage):
    site.signals = {"/signals/a": page(link="/x"), "/.well-known/tdmrep.json": (
        '[{"location": "/signals/*", "tdm-reservation": 1}]', None, "application/json")}
    assert crawl(site, storage, {"purpose": "tdm"}, maxDepth=0)["itemCount"] == 0
    site.signals["/.well-known/tdmrep.json"] = ("{broken", None, "application/json")
    rec = crawl(site, storage, {"purpose": "tdm", "requireSignal": True}, maxDepth=0)
    assert rec["itemCount"] == 0
    assert "not a valid file" in storage.kv(rec["id"]).get("EXCLUDED")[0]["reason"]


def test_child_runs_inherit_the_purpose(site, storage):
    site.signals = {"/signals/a": page(headers={"Content-Usage": "train-ai=n"}, link="/x")}
    rec = run_actor("pipeline", {"steps": [{"actor": "website-content-crawler", "input": {
        "startUrls": [site.base + "/signals/a"], "maxDepth": 0, "minIntervalSecs": 0, "purpose": "search"}}]},
        storage, allow_loopback=True, options={"purpose": "ai-train"})
    child = storage.load_run(rec["childRunIds"][0])
    assert child["options"]["purpose"] == "ai-train" and child["itemCount"] == 0


def test_every_page_actor_goes_through_the_gate(site, storage):
    ld = '<script type="application/ld+json">{"@type":"Article","headline":"SECRET-BODY","datePublished":"2026-01-01"}</script>'
    site.signals = {"/signals/a": page(head=ld, headers={"X-Robots-Tag": "noai"}, link="/x")}
    for actor in ("articles", "structured-data", "product-catalog", "events", "seo-audit", "contact-details", "change-monitor"):
        inp = {"startUrls": [site.base + "/signals/a"], "minIntervalSecs": 0}
        if actor == "change-monitor":
            inp["monitorName"] = "m"
        rec = run_actor(actor, inp, storage, allow_loopback=True, options={"purpose": "ai-train"})
        assert rec["stats"].get("usageExcluded", 0) >= 1, actor
        stored = "".join(p.read_text("utf-8", "replace") for p in storage.root.rglob("*") if p.is_file())
        assert "SECRET-BODY" not in stored, actor


def test_monitor_forgets_a_page_that_became_reserved(site, storage):
    site.signals = {"/signals/a": page(link="/x")}
    inp = {"startUrls": [site.base + "/signals/a"], "minIntervalSecs": 0, "monitorName": "r", "maxDepth": 0}
    run_actor("change-monitor", inp, storage, allow_loopback=True, options={"purpose": "ai-input"})
    site.signals = {"/signals/a": page(link="/x", headers={"X-Robots-Tag": "noai"})}
    run_actor("change-monitor", inp, storage, allow_loopback=True, options={"purpose": "ai-input"})
    assert storage.kv("monitor-r").get("SNAPSHOT")["pages"] == {}


def test_purpose_is_refused_where_it_cannot_be_enforced(storage):
    with pytest.raises(InputError, match="does not read usage signals"):
        run_actor("media-collector", {"query": "x"}, storage, options={"purpose": "ai-train"})
    with pytest.raises(InputError, match="needs a purpose"):
        run_actor("sitemap", {"startUrls": ["https://a.test/"]}, storage, options={"requireSignal": True})
    with pytest.raises(InputError, match="purpose"):
        run_actor("sitemap", {"startUrls": ["https://a.test/"]}, storage, options={"purpose": "fun"})


def test_usage_rights_actor(site, storage):
    site.signals = {"/signals/a": page(headers={"Content-Usage": "train-ai=n, search=y"})}
    site.robots_extra = "\nUser-agent: GPTBot\nDisallow: /signals/\n"
    rec = run_actor("usage-rights", {"startUrls": [site.base + "/signals/a", site.base + "/private/secret"],
                                     "minIntervalSecs": 0, "maxDepth": 0}, storage, allow_loopback=True)
    a, b = storage.dataset(rec["id"]).iter_items()
    assert (a["train-ai"], a["search"], a["tdm"], a["fetched"]) == ("disallowed", "allowed", "unknown", True)
    assert {e["signal"] for e in a["evidence"]} == {"content-usage", "ai-crawler-group"}
    assert b["fetched"] is False and "robots" in b["reason"]
    out = storage.kv(rec["id"]).get("OUTPUT")
    assert out["purposes"]["ai-train"] == {"allowed": 0, "disallowed": 1, "unknown": 1}
    assert "SECRET-BODY" not in (storage.root / "datasets" / rec["id"] / "items.jsonl").read_text()


# --- a run where nothing answered ---

def test_a_dead_network_ends_failed(storage, monkeypatch):
    monkeypatch.setattr("ww_scraper.compliance.RobotsCache.network_backoff", 0)
    rec = run_actor("website-content-crawler", {"startUrls": ["http://127.0.0.1:9/"]}, storage, allow_loopback=True)
    assert rec["status"] == "FAILED" and "no host answered" in rec["statusMessage"]


def test_one_dead_host_among_live_ones_does_not_fail_the_run(site, storage, monkeypatch):
    monkeypatch.setattr("ww_scraper.compliance.RobotsCache.network_backoff", 0)
    rec = run_actor("website-content-crawler", {"startUrls": ["http://127.0.0.1:9/", site.base + "/about"],
                                                "maxDepth": 0, "minIntervalSecs": 0}, storage, allow_loopback=True)
    assert rec["status"] == "SUCCEEDED" and rec["itemCount"] == 1 and rec["stats"]["failed"] == 1


def test_version_flag(capsys):
    from ww_scraper import __version__
    from ww_scraper.__main__ import main
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and __version__ in capsys.readouterr().out
