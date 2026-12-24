"""Offline structural tests for the source registry - no network required."""
import json
import pytest

from ww_scraper.models import Resource
from ww_scraper.sources import SOURCES, get_source


def test_all_sources_declare_contract():
    assert set(SOURCES) >= {"openverse", "wikimedia", "pexels", "met"}
    for name, src in SOURCES.items():
        assert src.name == name
        assert isinstance(src.allow_hosts, frozenset) and src.allow_hosts
        assert isinstance(src.api_hosts, frozenset) and len(src.api_hosts) == 1
        assert callable(getattr(src, "search", None))


def test_get_source():
    assert get_source("openverse") is SOURCES["openverse"]
    assert get_source("nope") is None


def test_pexels_without_key_yields_nothing():
    import os
    key = os.environ.pop("PEXELS_API_KEY", None)
    try:
        assert get_source("pexels").search(None, "anything", 5) == []
    finally:
        if key is not None:
            os.environ["PEXELS_API_KEY"] = key


def test_sources_assets_stay_on_allowlisted_hosts_fields():
    # allow_hosts are plain hostnames (no scheme/path), ready for the SSRF check
    for src in SOURCES.values():
        for h in src.allow_hosts:
            assert "/" not in h and ":" not in h and h == h.lower()


class _Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def iter_content(self, size):
        yield json.dumps(self._d).encode()

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _Sess:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def get(self, url, params=None, timeout=None, stream=False):
        self.calls.append((url, params))
        for prefix, resp in self.answers:
            if url.startswith(prefix):
                return resp
        raise AssertionError(url)


def test_met_uses_the_paginated_search_that_replaced_v1():
    # /v1/search answers 410 since 2026-10-01; /v1.1/search takes limit and offset
    obj = {"isPublicDomain": True, "primaryImage": "https://images.metmuseum.org/a.jpg",
           "primaryImageSmall": "https://images.metmuseum.org/a-s.jpg", "title": "Peak",
           "objectURL": "https://www.metmuseum.org/art/collection/search/1"}
    s = _Sess([("https://collectionapi.metmuseum.org/public/collection/v1.1/search",
                _Resp({"total": 2, "objectIDs": [1, 2]})),
               ("https://collectionapi.metmuseum.org/public/collection/v1/objects/", _Resp(obj))])
    out = get_source("met").search(s, "mountain", 1)
    url, params = s.calls[0]
    assert url.endswith("/v1.1/search") and params["limit"] >= 1 and params["offset"] == 0
    assert [r.title for r in out] == ["Peak"]


def test_the_hosts_of_a_source_may_move_within_its_domain():
    """Seen in 2026: thumbnails of Wikimedia went from upload. to thumb., images of The Met from images. to images2."""
    from ww_scraper.compliance import host_allowed
    for name, host in (("wikimedia", "thumb.wikimedia.org"), ("met", "images2.metmuseum.org"), ("pexels", "images.pexels.com"),
                       ("openverse", "api.openverse.org")):
        hosts = get_source(name).allow_hosts
        assert host_allowed(host, hosts) and not host_allowed(host + ".example", hosts)
        assert all(host_allowed(api, hosts) for api in get_source(name).api_hosts)


def test_wikimedia_gives_pictures_in_the_order_of_the_search():
    """The answer is sorted by page number, and holds books, sounds and films too."""
    def page(number, rank, kind):
        return {"index": rank, "title": f"File:{number}", "imageinfo": [
            {"mediatype": kind, "thumburl": f"https://upload.wikimedia.org/{number}.jpg", "extmetadata": {
                "Artist": {"value": '<a href="x">A. Photographer</a>'}, "LicenseShortName": {"value": "CC0"}}}]}
    found = {"11": page(11, 4, "BITMAP"), "12": page(12, 1, "OFFICE"), "13": page(13, 3, "DRAWING"),
             "14": page(14, 2, "BITMAP"), "15": {"index": 5, "title": "File:15"}}
    s = _Sess([("https://commons.wikimedia.org/w/api.php", _Resp({"query": {"pages": found}}))])
    assert [r.title for r in get_source("wikimedia").search(s, "lighthouse", 2)] == ["File:14", "File:13"]
    assert s.calls[0][1]["gsrlimit"] == 12
    everything = get_source("wikimedia").search(s, "lighthouse", 50)
    assert [r.title for r in everything] == ["File:14", "File:13", "File:11"] and s.calls[1][1]["gsrlimit"] == 50
    assert everything[0].author == "A. Photographer"


def test_search_reports_each_source(monkeypatch):
    import os

    import ww_scraper
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)

    class Broken:
        name, allow_hosts = "broken", frozenset({"x.example"})

        def search(self, session, query, limit):
            raise RuntimeError("HTTP 410 Gone")

    class Good:
        name, allow_hosts = "good", frozenset({"img.example"})

        def search(self, session, query, limit):
            return [Resource(source="good", title="a", url="https://img.example/a.jpg", license="CC0"),
                    Resource(source="good", title="b", url="https://img.example/b.jpg", license="CC BY 4.0"),
                    Resource(source="good", title="c", url="https://img.example/c.jpg")]

    srcs = {"broken": Broken(), "good": Good(), "pexels": get_source("pexels")}
    monkeypatch.setattr(ww_scraper, "get_source", srcs.get)
    monkeypatch.setattr("ww_scraper.verify.why_not", lambda s, r, **how: "img.example: HTTP 404" if r.title == "b" else "")
    report = {}
    out = ww_scraper.search("q", sources=list(srcs), report=report, session=object())
    assert [r.title for r in out] == ["a"]
    assert report["broken"]["error"] == "RuntimeError: HTTP 410 Gone"
    assert report["good"] == {"found": 3, "verified": 1, "refused": {"img.example: HTTP 404": 1, "no license given": 1}}
    assert "PEXELS_API_KEY" in report["pexels"]["skipped"]
    assert os.environ.get("PEXELS_API_KEY") is None


def test_an_image_is_downloaded_only_where_robots_txt_allows_it(monkeypatch):
    """The official API is asked under its own terms; every other host of a source has a robots.txt that counts."""
    import io

    from PIL import Image

    import ww_scraper
    from raw_site import RawSite, answer
    from ww_scraper.compliance import make_session

    png = io.BytesIO()
    Image.new("RGB", (3, 2)).save(png, "PNG")
    image = answer(200, png.getvalue(), "image/png")
    rules = answer(200, b"User-agent: *\nCrawl-delay: 0.2\nDisallow: /closed/", "text/plain")
    with RawSite({"/robots.txt": rules, "/open.png": image,
                  "/closed/a.png": image, "/moved.png": answer(302, b"", Location="/closed/a.png")}) as site:
        class Source:
            name, allow_hosts, api_hosts = "mine", frozenset({"127.0.0.1"}), frozenset()

            def search(self, session, query, limit):
                return [Resource(source="mine", title=path, url=site.base + path, license="CC0")
                        for path in ("/open.png", "/closed/a.png", "/moved.png")]
        monkeypatch.setattr(ww_scraper, "get_source", lambda name: Source())

        def found(report):
            site.asked.clear()
            session = make_session(0, allow_loopback=True)
            items = ww_scraper.search("q", sources=["mine"], session=session, report=report)
            return [r.title for r in items], session.limiter.interval("127.0.0.1")
        report = {}
        assert found(report) == (["/open.png"], 0.2) and "/closed/a.png" not in site.asked
        assert report["mine"] == {"found": 3, "verified": 1, "refused": {"127.0.0.1: disallowed by robots.txt": 2}}
        assert site.asked.count("/robots.txt") == 1
        Source.api_hosts = frozenset({"127.0.0.1"})
        assert len(found(report)[0]) == 3 and "/robots.txt" not in site.asked and "refused" not in report["mine"]


def _files(monkeypatch, *paths, **answers):
    """A source whose files are on a local server: paths are what its search finds."""
    import io

    from PIL import Image

    import ww_scraper
    from raw_site import RawSite, answer
    png = io.BytesIO()
    Image.new("RGB", (3, 2)).save(png, "PNG")
    site = RawSite({"/api": answer(200, b"{}", "application/json"), None: answer(200, png.getvalue(), "image/png"),
                    "/cut.png": answer(200, png.getvalue(), "image/png", Content_Length="99999")})

    class Source:
        name, allow_hosts, api_hosts = "met", frozenset({"127.0.0.1"}), frozenset()

        def search(self, session, query, limit):
            session.get(site.base + "/api").json()
            return [Resource(source="met", title=path, page=site.base, url=site.base + path, license="CC0") for path in paths]
    monkeypatch.setattr(ww_scraper, "get_source", lambda name: Source())
    return site, len(png.getvalue())


def test_a_file_that_breaks_off_costs_only_itself(monkeypatch):
    import ww_scraper
    from ww_scraper.compliance import make_session
    site, _ = _files(monkeypatch, "/a.png", "/cut.png", "/b.png")
    with site:
        report, told = {}, []
        found = ww_scraper.search("q", sources=["met"], session=make_session(0, allow_loopback=True), report=report,
                                  on_item=told.append)
    assert [r.title for r in found] == [r.title for r in told] == ["/a.png", "/b.png"]
    assert report == {"met": {"found": 3, "verified": 2, "refused": {"127.0.0.1: ChunkedEncodingError": 1}}}


def test_the_budgets_of_a_run_hold_for_media_too(storage, monkeypatch):
    """Its requests do not go through the crawler; they are counted all the same."""
    from ww_scraper.actor import run_actor
    site, size = _files(monkeypatch, "/a.png", "/b.png", "/c.png")

    def run(**options):
        site.asked.clear()
        rec = run_actor("media-collector", {"query": "q", "sources": ["met"], "minIntervalSecs": 0}, storage,
                        allow_loopback=True, options=options)
        assert rec["status"] == "SUCCEEDED", rec["statusMessage"]
        out = storage.kv(rec["defaultKeyValueStoreId"]).get("OUTPUT")
        assert out["items"] == rec["itemCount"] == rec["stats"]["items"]
        use = rec["stats"]
        return rec["itemCount"], use["requests"], use["bytes"], rec.get("statusMessage", ""), out["sources"]["met"]
    with site:
        assert run() == (3, 5, 2 + 3 * size, "", {"found": 3, "verified": 3})             # robots.txt is one of them
        assert run(maxRequests=4) == (2, 4, 2 + 2 * size, "stopped at maxRequests=4", {"found": 3, "verified": 2})
        assert run(maxBytes=size) == (1, 3, 2 + size, f"stopped at maxBytes={size}", {"found": 3, "verified": 1})
        assert run(maxItems=1)[:2] == (1, 3) and site.pages() == ["/api", "/a.png"]


@pytest.mark.parametrize("name, busy, fine", [
    ("openverse", _Resp({}, 504), {"results": [{"title": "Peak", "license": "by", "license_version": "4.0"}]}),
    # as Wikimedia Commons answered on 2026-12-24, with status 200: read as "nothing found" before
    ("wikimedia", _Resp({"error": {"code": "cirrussearch-too-busy-error", "info": "Search is currently too busy."}}),
     {"query": {"pages": {"1": {"title": "Peak", "imageinfo": [{"mediatype": "BITMAP"}]}}}}),
    ("met", _Resp({}, 503), {"objectIDs": [1], "isPublicDomain": True, "primaryImage": "x", "title": "Peak"})])
def test_a_busy_api_is_asked_once_more_and_then_reported(monkeypatch, name, busy, fine):
    monkeypatch.setattr("time.sleep", lambda s: None)
    answers = []

    class S:
        def get(self, url, params=None, timeout=None, stream=False):
            return answers.pop(0) if len(answers) > 1 else answers[0]
    answers[:] = [busy, _Resp(fine)]
    assert [r.title for r in get_source(name).search(S(), "mountain", 1)] == ["Peak"]
    answers[:] = [busy]
    with pytest.raises(RuntimeError, match="50[34]|too-busy-error: Search is currently too busy"):
        get_source(name).search(S(), "mountain", 1)


def test_an_item_says_in_one_line_whose_it_is_and_on_what_terms():
    by = Resource(source="openverse", title="Peak", author="Ann Lee", page="https://a.example/p", license="CC BY 4.0",
                  license_url="https://creativecommons.org/licenses/by/4.0/")
    assert by.to_dict()["attribution"] == (
        '"Peak" by Ann Lee, https://a.example/p, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)')
    free = Resource(source="met", title="Vase", url="https://a.example/v.jpg", license="CC0")
    assert free.attribution == '"Vase", https://a.example/v.jpg, CC0'


def test_an_api_that_never_stops_answering_costs_only_its_source(monkeypatch):
    """The whole answer was kept in memory, however large it was."""
    from raw_site import RawSite
    from ww_scraper.compliance import make_session
    from ww_scraper.sources import base

    def endless(site, conn):
        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n{"a": "')
        while True:
            conn.sendall(b"x" * 65536)
    monkeypatch.setattr(base, "MOST", 1 << 20)
    with RawSite({"/api": endless}) as site:
        with pytest.raises(RuntimeError, match="more than 1 MB"):
            base.ask(make_session(0, allow_loopback=True), site.base + "/api")


def test_an_answer_nobody_expects_is_an_error_and_an_odd_record_costs_only_itself(monkeypatch):
    good = {"title": "Peak", "thumbnail": "https://api.openverse.org/t"}
    for answer, found in (({"results": [None, "x", {"tags": 5}, good]}, ["Peak"]), ({"results": []}, []), ({}, []),
                          ({"results": [None, 7]}, "none of its records can be read .AttributeError"),
                          ([good], "something else than an object"), ({"error": "Not allowed"}, "the API says Not allowed")):
        s = _Sess([("https://api.openverse.org", _Resp(answer))])
        if isinstance(found, str):
            with pytest.raises(RuntimeError, match=found):
                get_source("openverse").search(s, "mountain", 5)
        else:
            assert [r.title for r in get_source("openverse").search(s, "mountain", 5)] == found


def test_the_command_line_says_why_a_source_gave_nothing(monkeypatch, capsys):
    from ww_scraper import __main__ as cli

    def search(query, report=None, **how):
        report.update(met={"found": 2, "verified": 0, "refused": {"images2.example: HTTP 404": 2}},
                      wikimedia={"found": 0, "verified": 0, "error": "RuntimeError: the API says too busy"})
        return []
    monkeypatch.setattr(cli, "search", search)
    assert cli.main(["lighthouse"]) == 1
    said = capsys.readouterr()
    assert said.err.splitlines() == ["ww-scraper: met: 2 of 2 not taken: images2.example: HTTP 404",
                                     "ww-scraper: wikimedia: failed: RuntimeError: the API says too busy"] and not said.out
