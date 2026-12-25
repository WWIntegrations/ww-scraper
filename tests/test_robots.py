"""RFC 9309 robots.txt rules: groups, wildcards, longest match, linear matching."""
import time

import pytest

from ww_scraper.robots import RobotsRules, pattern_matches, product_token

UA = "ww-scraper/0.3.0 (+https://example.org) python-requests"


def rules(text):
    return RobotsRules(text)


def test_product_token():
    assert product_token(UA) == "ww-scraper"
    assert product_token("") == ""


def test_no_rules_and_robots_txt_itself_are_allowed():
    r = rules("")
    assert r.can_fetch(UA, "https://a.test/anything")
    assert rules("User-agent: *\nDisallow: /").can_fetch(UA, "https://a.test/robots.txt")


def test_wildcard_and_end_anchor():
    r = rules("User-agent: *\nDisallow: /*.pdf$\nDisallow: /tmp*/x\nDisallow: /exact$")
    assert not r.can_fetch(UA, "https://a.test/files/a.pdf")
    assert r.can_fetch(UA, "https://a.test/files/a.pdf?download=1")   # $ anchors the end
    assert not r.can_fetch(UA, "https://a.test/tmp123/x/y")
    assert r.can_fetch(UA, "https://a.test/tmp123/y")
    assert not r.can_fetch(UA, "https://a.test/exact")
    assert r.can_fetch(UA, "https://a.test/exact/more")


def test_longest_match_wins_and_allow_wins_a_tie():
    r = rules("User-agent: *\nDisallow: /shop/\nAllow: /shop/public/\nDisallow: /a\nAllow: /a")
    assert not r.can_fetch(UA, "https://a.test/shop/cart")
    assert r.can_fetch(UA, "https://a.test/shop/public/item")
    assert r.can_fetch(UA, "https://a.test/a")
    d = r.decide(UA, "https://a.test/shop/public/item")
    assert d == {"allowed": True, "group": "*", "rule": "allow", "pattern": "/shop/public/"}


def test_specific_group_replaces_star_group():
    r = rules("User-agent: *\nDisallow: /\n\nUser-agent: WW-Scraper\nDisallow: /private/")
    assert r.can_fetch(UA, "https://a.test/page")
    assert not r.can_fetch(UA, "https://a.test/private/x")
    assert not r.can_fetch("otherbot/1.0", "https://a.test/page")


def test_groups_with_several_agents_and_merged_groups():
    r = rules("User-agent: a\nUser-agent: b\nDisallow: /x\n\nUser-agent: a\nDisallow: /y\nCrawl-delay: 7")
    assert not r.can_fetch("a/1", "https://a.test/x") and not r.can_fetch("a/1", "https://a.test/y")
    assert not r.can_fetch("b/1", "https://a.test/x") and r.can_fetch("b/1", "https://a.test/y")
    assert r.crawl_delay("a/1") == 7.0 and r.crawl_delay("b/1") is None


def test_empty_disallow_is_no_rule_and_query_is_matched():
    r = rules("User-agent: *\nDisallow:\nDisallow: /search?q=")
    assert r.can_fetch(UA, "https://a.test/")
    assert not r.can_fetch(UA, "https://a.test/search?q=x")
    assert r.can_fetch(UA, "https://a.test/search")


def test_percent_encoding_is_normalised():
    r = rules("User-agent: *\nDisallow: /a%3cd\nDisallow: /café")
    assert not r.can_fetch(UA, "https://a.test/a%3Cd")
    assert not r.can_fetch(UA, "https://a.test/caf%C3%A9/menu")


def test_sitemaps_comments_and_junk_lines():
    r = rules("# hi\nSitemap: https://a.test/s.xml\nDisallow: /early\nFoo: bar\n"
              "User-agent: * # all\nDisallow: /x # why\nSitemap: https://a.test/s.xml")
    assert r.site_maps() == ["https://a.test/s.xml"]
    assert r.ignored_lines == 2                       # the early rule and the unknown key
    assert not r.can_fetch(UA, "https://a.test/x") and r.can_fetch(UA, "https://a.test/early")
    assert rules("").site_maps() is None


def test_bad_crawl_delay_is_ignored():
    r = rules("User-agent: *\nCrawl-delay: soon\nCrawl-delay: -1\nCrawl-delay: nan\nCrawl-delay: inf")
    assert r.crawl_delay(UA) is None


def test_matching_is_linear_on_hostile_patterns():
    pattern = "/" + "*a" * 2000
    path = "/" + "a" * 20000 + "b"
    t0 = time.process_time()
    assert pattern_matches(pattern, path)
    assert not pattern_matches(pattern + "c$", path)
    assert time.process_time() - t0 < 1.0


@pytest.mark.parametrize("path", [
    "/private/x", "/%70rivate/x", "//private/x", "/%2fprivate/x", "/private%2fx", "/%5cprivate%5cx", "/./private", "/%2e/private",
    "/a/../private/x", "/a/%2e%2e/private/x", "/a/..%2fprivate/x", "/a/..;/private/x", "/a/..;x=1/private/x",
    "/x$", "/x%24", "/a*b", "/a%2Ab"])
def test_a_path_is_asked_about_as_written_and_as_a_server_reads_it(path):
    r = rules("User-agent: *\nDisallow: /private\nDisallow: /x%24\nDisallow: /a%2Ab")
    assert not r.can_fetch(UA, "https://a.test" + path)


@pytest.mark.parametrize("path", ["/a/private", "/x", "/aXb", "/q?next=/private/x", "/q?u=..%2fprivate", "/a%252f..%252fprivate"])
def test_a_path_that_only_looks_like_it_is_not_refused(path):
    assert rules("User-agent: *\nDisallow: /private\nDisallow: /x%24\nDisallow: /a%2Ab").can_fetch(UA, "https://a.test" + path)


@pytest.mark.parametrize("name", ["ww-scraper/2.0", "ww-scraper *", "WW-Scraper", UA])
def test_the_name_of_a_crawler_may_come_with_more(name):
    r = rules(f"User-agent: {name}\nDisallow: /private\n\nUser-agent: *\nAllow: /")
    assert not r.can_fetch(UA, "https://a.test/private") and r.can_fetch(UA, "https://a.test/open")


def test_every_rule_of_a_long_file_counts():
    many = "User-agent: *\n" + "".join(f"Disallow: /p{i}\n" for i in range(20_000)) + "\n" * 40_000 + "Disallow: /last"
    r = rules(many)
    assert not r.can_fetch(UA, "https://a.test/p19999") and not r.can_fetch(UA, "https://a.test/last")
    assert r.can_fetch(UA, "https://a.test/open")


@pytest.mark.parametrize("text", [
    "\ufeffUser-agent: *\nDisallow: /private", "User-agent *\nDisallow /private", "User-agent: *\nDissallow: /private",
    "useragent: *\nDisallow: https://a.test/private", "User-agent: *\rDisallow:\t/private\r"])
def test_a_line_is_read_the_way_its_owner_meant_it(text):
    r = rules(text)
    assert not r.can_fetch(UA, "https://a.test/private/x") and r.can_fetch(UA, "https://a.test/open")
