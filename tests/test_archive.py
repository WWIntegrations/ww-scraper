"""Archive, offline replay and the manifest."""
import gzip
import json
import random
import re
import threading
import time

import pytest

from raw_site import RawSite, answer
from ww_scraper import archive
from ww_scraper.__main__ import main
from ww_scraper.actor import Actor, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.archive import ArchiveReader, archive_dir, compare_items, replay, verify
from ww_scraper.storage import StorageError


@pytest.fixture
def no_network(monkeypatch):
    """Any lookup or connection from here on is an error."""
    import socket

    def refuse(*a, **k):
        raise AssertionError(f"network used in a replay: {a[:2]}")

    def off():
        monkeypatch.setattr(socket, "getaddrinfo", refuse)
        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket, "create_connection", refuse)
    return off


def crawl(site, storage, actor="website-content-crawler", start="/", options=None, **inp):
    return run_actor(actor, dict({"startUrls": [site.base + start], "minIntervalSecs": 0}, **inp), storage,
                     allow_loopback=True, options=dict({"archive": True}, **(options or {})))


def warc_text(storage, rec):
    return gzip.decompress((archive_dir(storage, rec["id"]) / "run.warc.gz").read_bytes()).decode("utf-8", "replace")


@pytest.mark.parametrize("actor,inp", [
    ("website-content-crawler", {}), ("website-content-crawler", {"maxConcurrency": 4}), ("seo-audit", {"maxPages": 1}),
    ("sitemap", {}), ("link-checker", {}), ("structured-data", {"maxPages": 1}), ("feed-reader", {}), ("robots-audit", {}),
    ("security-headers", {}), ("llms-txt", {}), ("contact-details", {}), ("usage-rights", {}),
])
def test_replay_gives_the_same_items_without_the_network(site, storage, no_network, actor, inp):
    rec = crawl(site, storage, actor, **inp)
    assert rec["status"] == "SUCCEEDED" and rec["itemCount"] >= 1
    hits = len(site.hits)
    no_network()
    out = replay(storage, rec["id"])
    assert (out["same"], out["changed"], out["onlyBefore"], out["onlyAfter"], out["notArchived"]) == (rec["itemCount"], [], 0, 0, 0)
    assert len(site.hits) == hits


def test_replay_of_a_run_that_calls_others_and_leaves_shared_storages_alone(site, storage, no_network):
    steps = [{"actor": "website-content-crawler", "input": {"startUrls": [site.base + "/about"], "maxDepth": 0, "minIntervalSecs": 0}}]
    rec = run_actor("pipeline", {"steps": steps}, storage, allow_loopback=True, options={"archive": True, "datasetName": "keep"})
    before = storage.named_dataset("keep").count()
    no_network()
    out = replay(storage, rec["id"])
    assert out["status"] == "SUCCEEDED" and out["notArchived"] == 0 and out["onlyBefore"] == 0
    assert storage.named_dataset("keep").count() == before
    assert not (storage.root / "archives" / storage.load_run(rec["id"])["childRunIds"][0]).exists()


def test_replay_with_a_new_recipe_reads_the_old_pages(site, storage, no_network):
    html = "<title>x</title><main><h1>{}</h1><p class='a'>{}</p><p class='b'>{}</p></main>"
    for i, row in enumerate((("Oak", "old", "Red"), ("Elm", "older", "Blue"), ("Fir", "oldest", "Green")), 1):
        site.signals[f"/signals/{i}"] = (html.format(*row), None, None)
    url = [f"{site.base}/signals/{i}" for i in (1, 2, 3)]
    ex = [{"url": url[0], "fields": {"name": "Oak", "colour": "old"}}, {"url": url[1], "fields": {"name": "Elm", "colour": "older"}}]
    rec = run_actor("extract", {"startUrls": url, "examples": ex, "minIntervalSecs": 0}, storage, allow_loopback=True, options={"archive": True})
    recipe = storage.kv(rec["id"]).get("RECIPE")
    no_network()
    assert replay(storage, rec["id"])["same"] == 3
    for loc in recipe["fields"]["colour"]["locators"]:
        if loc["kind"] == "name":
            loc["name"] = "class=b"
    recipe["fields"]["colour"]["locators"] = [x for x in recipe["fields"]["colour"]["locators"] if x["kind"] == "name"]
    out = replay(storage, rec["id"], {"recipe": recipe})
    assert out["same"] == 0 and {tuple(c["fields"]) for c in out["changed"]} == {("evidence", "fields")}


def test_a_url_outside_the_archive_fails_loudly(site, storage, no_network, capsys):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    no_network()
    out = replay(storage, rec["id"], {"startUrls": [site.base + "/", "https://other.test/"]})
    assert out["notArchived"] >= 1 and out["status"] == "FAILED" or out["notArchived"] >= 1
    assert main(["replay", rec["id"], "--storage", str(storage.root), "--input", json.dumps({"startUrls": [site.base + "/"]})]) == 1
    assert main(["replay", rec["id"], "--storage", str(storage.root)]) == 0
    assert main(["replay", "nope", "--storage", str(storage.root)]) == 2


def test_errors_redirects_and_refused_addresses_replay_the_same(site, storage, no_network, monkeypatch):
    monkeypatch.setattr("ww_scraper.compliance.RobotsCache.network_backoff", 0)
    rec = run_actor("website-content-crawler", {"startUrls": [site.base + p for p in (
        "/redirect-1", "/redirect-ssrf", "/missing", "/file.pdf", "/private/secret", "/big")] + ["http://127.0.0.1:9/"],
        "maxDepth": 0, "minIntervalSecs": 0, "maxBytesPerPage": 100_000}, storage, allow_loopback=True, options={"archive": True})
    before = storage.kv(rec["id"]).get("FAILED_REQUESTS")
    no_network()
    out = replay(storage, rec["id"])
    side = archive.Storage(out["storage"])
    assert side.kv(out["replayId"]).get("FAILED_REQUESTS") == before and len(before) >= 5


def test_excluded_and_noindex_pages_are_not_in_the_archive(site, storage, no_network):
    body = "<title>t</title>{}<main><p>SECRET-BODY</p></main>"
    site.signals = {"/signals/a": (body.format(""), {"X-Robots-Tag": "noai"}, None),
                    "/signals/b": (body.format("<meta name=robots content=noindex>"), None, None)}
    rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/signals/a", site.base + "/signals/b"], "maxDepth": 0,
                    "minIntervalSecs": 0}, storage, allow_loopback=True, options={"archive": True, "purpose": "ai-train"})
    text = warc_text(storage, rec)
    assert "SECRET-BODY" not in text and "usage: ai-train not permitted" in text and "noindex, content not kept" in text
    no_network()
    out = replay(storage, rec["id"])
    side = archive.Storage(out["storage"])
    left = side.kv(out["replayId"]).get("EXCLUDED")
    assert {e["url"].removeprefix(site.base): e["reason"].partition(":")[0] for e in left} == {
        "/signals/a": "usage", "/signals/b": "noindex"}


def test_noindex_is_honoured_wherever_it_is_said(site, storage, no_network, monkeypatch):
    far = "<title>t</title>" + "<!-- x -->" * 9000 + "<main><p>FAR-BODY</p></main><meta name=robots content=noindex>"
    head = {"X-Robots-Tag": "noindex"}
    site.signals = {"/signals/far": (far, None, None),
                    "/signals/two": ("<meta name=robots content='otherbot: nofollow'><meta name=' ROBOTS ' content=noindex>"
                                     "<main><p>TWO-BODY</p></main>", None, None),
                    "/signals/file": ("FILE-BODY", head, "text/plain"),
                    "/signals/map.xml": ("<urlset><url><loc>http://x.test/MAP-BODY</loc></url></urlset>", head,
                                         "application/xml")}

    class Reads(Actor):
        name = title = description = "reads"

        def run(self, ctx):
            c = ctx.crawler()
            for name in ("far", "two", "file", "map.xml"):
                r = c.fetch(f"{site.base}/signals/{name}", accept_types=None)
                ctx.push_data({"name": name, "error": r.error, "body": len(r.body)})
    monkeypatch.setitem(ACTORS, "reads", Reads())
    rec = run_actor("reads", {}, storage, allow_loopback=True, options={"archive": True})
    assert [i["error"] for i in storage.dataset(rec["id"]).items()] == [""] * 4
    text = warc_text(storage, rec)
    assert not [b for b in ("FAR-BODY", "TWO-BODY", "FILE-BODY") if b in text] and "MAP-BODY" in text
    no_network()
    out = replay(storage, rec["id"])
    assert out["noindexPages"] == 3 and out["notArchived"] == 0 and out["same"] == 1


def test_odd_characters_and_secrets_in_addresses(tmp_path):
    from ww_scraper.actor import mask_secrets
    w = archive.ArchiveWriter(tmp_path / "a", "r", lambda t: mask_secrets(t, ["hunter2"]))
    odd = "https://a.test/x\u2028y\u0085z"
    w.response("GET", odd, 200, [], b"one")
    w.response("GET", "https://a.test/?q=hunter2", 302, [("Location", "https://u:pw@b.test/?token=xyzzy&q=hunter2")], b"")
    w.note("https://a.test/e", "error", {"error": "cannot reach https://b.test/?token=xyzzy", "more": ["hunter2"]})
    for i, value in enumerate(("/cb?token=xyzzy&x=1", "https://b.test/#access_token=xyzzy", "../y?a=1&amp;key=xyzzy")):
        w.response("GET", f"https://a.test/{i}", 302, [("Location", value), ("Refresh", f"0; url={value}"),
                                                       ("Link", f"<{value}>; rel=next")], b"")
    accents = "/żółć".encode().decode("latin-1")            # as http.client hands over a UTF-8 header
    w.response("GET", "https://a.test/pl", 302, [("Location", accents), ("Server", "x ")], b"")
    r = ArchiveReader(tmp_path / "a", lambda t: mask_secrets(t, ()))
    assert b"".join(r.response("GET", odd).iter_content(9)) == b"one"
    assert dict(r.response("GET", "https://a.test/pl").headers) == {"Location": accents, "Server": "x "}
    assert dict(r.response("GET", "https://a.test/0").headers) == {
        "Location": "/cb?token=[secret]&x=1", "Refresh": "0; url=/cb?token=[secret]&x=1", "Link": "</cb?token=[secret]&x=1>; rel=next"}
    text = gzip.decompress((tmp_path / "a" / "run.warc.gz").read_bytes()).decode() + (tmp_path / "a" / "index.jsonl").read_text()
    assert not [s for s in ("hunter2", "xyzzy", "u:pw") if s in text]    # none a record id could hold
    # the redirect leads to an address the replay can look up again
    assert r.response("GET", "https://a.test/?q=[secret]").headers["location"] == "https://b.test/?token=[secret]&q=[secret]"


def test_cookie_values_and_line_breaks_do_not_reach_the_archive(site, storage, tmp_path):
    rec = crawl(site, storage, maxDepth=0)
    text = warc_text(storage, rec)
    assert "SECRETVALUE" not in text and "sid=; HttpOnly" in text
    w = archive.ArchiveWriter(tmp_path / "a", "r")
    w.response("GET", "https://a.test/\r\nWARC-Type: x", 200, [("X", "1\r\nSet-Cookie: a=b"), ("Content-Encoding", "gzip")], b"hello")
    raw = gzip.decompress((tmp_path / "a" / "run.warc.gz").read_bytes()).decode()
    assert "\nWARC-Type: x" not in raw and "\nSet-Cookie" not in raw and "X-Archive-Orig-Content-Encoding: gzip" in raw
    r = ArchiveReader(tmp_path / "a").response("GET", "https://a.test/\r\nWARC-Type: x")
    assert b"".join(r.iter_content(2)) == b"hello" and r.headers["content-encoding"] == "gzip"


def test_an_audit_of_a_noindex_page_differs_and_the_replay_says_why(site, storage, no_network):
    rec = crawl(site, storage, "seo-audit", start="/noindex")
    no_network()
    out = replay(storage, rec["id"])
    assert out["noindexPages"] == 1 and out["notArchived"] == 0 and "title" in out["changed"][0]["fields"]


# --- manifest ---

def test_verify_finds_every_kind_of_change(site, storage, capsys):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    root = rec["archive"]["root"]
    rid, args = rec["id"], ["verify", rec["id"], "--storage", str(storage.root)]
    assert verify(storage, rid, root)["ok"] and main([*args, "--root", root]) == 0
    items = storage.root / "datasets" / rid / "items.jsonl"
    good = items.read_bytes()
    items.write_bytes(good.replace(b"About", b"Bbout"))
    assert verify(storage, rid)["problems"] == [f"datasets/{rid}/items.jsonl: changed"] and main(args) == 1
    items.write_bytes(good)
    storage.kv(rid).set("ADDED", "x")
    assert any("added after the run" in p for p in verify(storage, rid)["problems"])
    storage.kv(rid).delete("ADDED")
    warc = archive_dir(storage, rid) / "run.warc.gz"
    warc.rename(warc.with_suffix(".x"))
    assert any("missing" in p for p in verify(storage, rid)["problems"])
    warc.with_suffix(".x").rename(warc)
    # rewriting the manifest passes the file check, but not the root hash kept elsewhere
    items.write_bytes(good.replace(b"About", b"Bbout"))
    archive.write_manifest(storage, storage.load_run(rid))
    assert verify(storage, rid)["ok"] and not verify(storage, rid, root)["ok"]


def test_verify_does_not_follow_paths_out_of_the_storage(site, storage, tmp_path):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    path = archive_dir(storage, rec["id"]) / "manifest.json"
    m = json.loads(path.read_text())
    m["files"].append({"path": "../../etc/passwd", "bytes": 1, "sha256": "x"})
    path.write_text(json.dumps(m))
    assert any("outside the storage" in p for p in verify(storage, rec["id"])["problems"])
    path.write_text("{")
    assert not verify(storage, rec["id"])["ok"]
    for bad in ("../x", "a/b", ""):
        with pytest.raises(StorageError):
            verify(storage, bad)


def test_a_changed_record_is_refused_by_the_replay(site, storage):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    warc = archive_dir(storage, rec["id"]) / "run.warc.gz"
    index = [json.loads(x) for x in (archive_dir(storage, rec["id"]) / "index.jsonl").read_text().splitlines()]
    e = next(x for x in index if x["type"] == "response" and x["url"].endswith("/about"))
    data = warc.read_bytes()
    raw = gzip.decompress(data[e["offset"]:e["offset"] + e["length"]]).replace(b"About us", b"About me")
    new = gzip.compress(raw, mtime=0).ljust(e["length"], b"\0")[:e["length"]]
    warc.write_bytes(data[:e["offset"]] + new + data[e["offset"] + e["length"]:])
    out = replay(storage, rec["id"])
    assert out["status"] == "FAILED" and ("changed" in out["statusMessage"] or "damaged" in out["statusMessage"])


@pytest.mark.parametrize("change", [
    {"offset": -1}, {"offset": "x"}, {"offset": 1 << 90}, {"offset": float("nan")}, {"length": -5}, {"length": None}, {"status": "200"},
    {"read": "much"}, {"url": ["a"]}, {"type": {}}], ids=str)
def test_a_damaged_index_is_called_damaged(site, storage, change):
    """An archive can come from somebody else: a number that is none ended the replay with a traceback."""
    rec = crawl(site, storage, start="/about", maxDepth=0)
    path = archive_dir(storage, rec["id"]) / "index.jsonl"
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    path.write_text("\n".join(json.dumps({**e, **change} if e["type"] == "response" else e) for e in lines))
    with pytest.raises(StorageError, match="index.jsonl is damaged"):
        replay(storage, rec["id"])


@pytest.mark.parametrize("size", ["", "-1", "9" * 5000, "\u00b2", "10"])
def test_a_record_of_another_length_is_refused(site, storage, size):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    folder = archive_dir(storage, rec["id"])
    entries = [json.loads(x) for x in (folder / "index.jsonl").read_text().splitlines()]
    data, new = (folder / "run.warc.gz").read_bytes(), b""
    for e in entries:
        raw = gzip.decompress(data[e["offset"]:e["offset"] + e["length"]])
        raw = re.sub(rb"(\r\nContent-Length: )[0-9]+", lambda m: m[1] + size.encode(), raw, count=1)
        e["offset"], e["length"] = len(new), len(gzip.compress(raw, mtime=0))
        new += gzip.compress(raw, mtime=0)
    (folder / "run.warc.gz").write_bytes(new)
    (folder / "index.jsonl").write_text("\n".join(map(json.dumps, entries)))
    out = replay(storage, rec["id"])
    assert out["status"] == "FAILED" and "was changed" in out["statusMessage"]


def test_runs_without_an_archive_and_actors_that_cannot_be_replayed(site, storage):
    rec = crawl(site, storage, start="/about", options={"archive": False})
    assert "archive" not in rec and not (storage.root / "archives").exists()
    with pytest.raises(StorageError, match="archive option"):
        replay(storage, rec["id"])


def test_a_replay_starts_no_actor_that_cannot_be_replayed(storage, no_network, monkeypatch):
    """A pipeline that calls such an actor called it again: its answers came from the network."""
    asked = []

    class Elsewhere(Actor):
        name, replayable = "test-elsewhere", False

        def run(self, ctx):
            asked.append(ctx.run_id)
            ctx.push_data({"url": "https://a.test/"})

    monkeypatch.setitem(ACTORS, "test-elsewhere", Elsewhere())
    rec = run_actor("test-elsewhere", {}, storage, options={"archive": True})
    with pytest.raises(StorageError, match="cannot be replayed"):
        replay(storage, rec["id"])
    rec = run_actor("pipeline", {"steps": [{"actor": "test-elsewhere", "input": {}}]}, storage, options={"archive": True})
    assert len(asked) == 2
    no_network()
    out = replay(storage, rec["id"])
    side = archive.Storage(out["storage"])
    [child] = [side.load_run(i) for i in side.load_run(out["replayId"])["childRunIds"]]
    assert len(asked) == 2 and child["status"] == "FAILED" and "cannot be replayed" in child["statusMessage"]


def test_purge_and_delete_take_the_archive_along(site, storage):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    replay(storage, rec["id"])
    assert storage.delete_run(rec["id"])
    assert not any((storage.root / "archives").iterdir()) and not any((storage.root / "replays").iterdir())


def test_the_archives_alone_can_be_purged(site, storage, capsys):
    rec = crawl(site, storage, start="/about", maxDepth=0)
    plain = crawl(site, storage, start="/about", options={"archive": False})
    replay(storage, rec["id"])
    args = ["purge", "--older-than", "0h", "--archives", "--storage", str(storage.root)]
    assert main([*args, "--dry-run"]) == 0 and "would delete 1 archive(s)" in capsys.readouterr().out
    assert archive_dir(storage, rec["id"]).exists()
    assert main(args) == 0
    assert not archive_dir(storage, rec["id"]).exists() and not (storage.root / "replays" / rec["id"]).exists()
    assert storage.load_run(rec["id"]) and storage.dataset(rec["id"]).count() == 1 and storage.load_run(plain["id"])


@pytest.mark.parametrize("why", ["size", "disk", "write"])
def test_an_archive_that_cannot_grow_never_stops_the_run(site, storage, monkeypatch, why):
    options = {}
    if why == "size":
        options["archiveMaxMb"] = 1
        monkeypatch.setattr(archive, "DEFAULT_MAX_MB", 0)
        noise = random.Random(1)
        big = "<title>big {}</title><main><p>{}</p></main>"
        site.signals = {f"/signals/{i}": (big.format(i, noise.randbytes(200_000).hex()), None, None)
                        for i in range(6)}
        urls = [f"{site.base}/signals/{i}" for i in range(6)]
    else:
        urls = [site.base + "/about"]
        if why == "disk":
            monkeypatch.setattr(archive.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
        else:
            def full(*a, **k):
                raise OSError(28, "No space left on device")
            monkeypatch.setattr(archive, "open", full, raising=False)
    rec = run_actor("website-content-crawler", {"startUrls": urls, "maxDepth": 0, "minIntervalSecs": 0}, storage,
                    allow_loopback=True, options={"archive": True, **options})
    assert rec["status"] == "SUCCEEDED" and rec["itemCount"] == len(urls)
    assert rec["archive"]["complete"] is False and rec["archive"]["reason"]
    if why == "size":
        assert rec["archive"]["bytes"] <= 1024 * 1024 and "size limit" in rec["archive"]["reason"]
        out = verify(storage, rec["id"])
        assert out["ok"] and out["archiveComplete"] is False
        again = replay(storage, rec["id"])
        assert again["notArchived"] > 0 and again["onlyBefore"] > 0      # said, not hidden


def test_archive_options_are_checked(storage):
    from ww_scraper.actor import InputError
    with pytest.raises(InputError, match="archiveMaxMb"):
        run_actor("sitemap", {"startUrls": ["https://a.test/"]}, storage, options={"archiveMaxMb": 5})


def test_an_actor_that_asks_the_network_itself_cannot_do_so_in_a_replay(site, storage, no_network, monkeypatch):
    from ww_scraper import actors
    from ww_scraper.actor import Actor

    class Direct(Actor):
        name = "direct"
        input_schema = {"type": "object", "properties": {}}

        def run(self, ctx):
            ctx.push_data({"status": ctx.session.get(site.base + "/about").status_code})
    monkeypatch.setitem(actors.ACTORS, "direct", Direct())
    rec = run_actor("direct", {}, storage, allow_loopback=True, options={"archive": True})
    assert rec["status"] == "SUCCEEDED"
    no_network()
    out = replay(storage, rec["id"])
    assert out["status"] == "FAILED" and "asked the network directly" in out["statusMessage"]


def test_compare_items():
    a = [{"url": "1", "x": 1, "crawledAt": "a"}, {"url": "2", "x": 1}, {"url": "3"}]
    b = [{"url": "1", "x": 1, "crawledAt": "b"}, {"url": "2", "x": 2}, {"url": "4"}]
    assert compare_items(a, b) == {"same": 1, "changed": [{"url": "2", "fields": ["x"]}], "onlyBefore": 1, "onlyAfter": 1}


def leaf(n, links=""):
    return answer(body=f"<title>Page {n}</title><main><h1>Page {n}</h1><p>Text of page {n}.</p>{links}</main>".encode())


def pages_site(n):
    links = "".join(f"<a href='/{i}'>{i}</a> " for i in range(1, n))
    return RawSite({"/": leaf(0, links), None: answer(404, b"none"), **{f"/{i}": leaf(i) for i in range(1, n)}})


@pytest.mark.parametrize("stop_at", [2, 4, 5])
def test_a_run_that_was_stopped_and_went_on_replays_whole(storage, no_network, stop_at):
    """The answer that was cut off by the stop came first in the archive, and the replay took it for the page."""
    with pages_site(6) as site:
        stop = threading.Event()

        def half(server, conn, whole=leaf(stop_at)):
            conn.sendall(whole[:-20])
            stop.set()
            time.sleep(.3)

        site.answers[f"/{stop_at}"] = half
        data = {"startUrls": [site.base + "/"], "minIntervalSecs": 0}
        rec = run_actor("website-content-crawler", data, storage, allow_loopback=True, options={"archive": True},
                        abort_event=stop)
        assert rec["status"] == "ABORTED"
        site.answers[f"/{stop_at}"] = leaf(stop_at)
        rec = run_actor("website-content-crawler", None, storage, run_id=rec["id"], allow_loopback=True)
        assert rec["status"] == "SUCCEEDED" and rec["itemCount"] == 6
    no_network()
    out = replay(storage, rec["id"])
    assert (out["same"], out["changed"], out["onlyBefore"], out["onlyAfter"], out["notArchived"]) == (6, [], 0, 0, 0)


def test_each_called_run_gets_the_answer_it_got(storage, no_network):
    """Two steps read one page, which changed between them."""
    def texts(where, rec):
        return [next(where.dataset(i).iter_items())["markdown"] for i in where.load_run(rec)["childRunIds"]]

    with RawSite({"/": lambda server, conn: conn.sendall(leaf(server.asked.count("/")))}) as site:
        step = {"actor": "website-content-crawler", "input": {"startUrls": [site.base + "/"], "maxDepth": 0, "minIntervalSecs": 0}}
        rec = run_actor("pipeline", {"steps": [step, step]}, storage, allow_loopback=True, options={"archive": True})
    before = texts(storage, rec["id"])
    assert "Page 1" in before[0] and "Page 2" in before[1]
    no_network()
    out = replay(storage, rec["id"])
    assert texts(archive.Storage(out["storage"]), out["replayId"]) == before


def test_a_replay_knows_what_the_run_knew(storage, no_network):
    """In a replay every posting was new, and of a page monitor there was no replay at all."""
    def jobs(n):
        ads = [{"@type": "JobPosting", "title": f"Job {i}", "identifier": {"value": str(i)}, "hiringOrganization": {"name": "Firm"}}
               for i in range(n)]
        return answer(body=f"<title>Jobs</title><script type='application/ld+json'>{json.dumps(ads)}</script><p>Jobs</p>".encode())

    def go(actor, **more):
        return run_actor(actor, {"minIntervalSecs": 0, **more}, storage, allow_loopback=True, options={"archive": True})

    with pages_site(3) as site:
        site.answers["/jobs"] = jobs(4)
        watch = {"boards": [site.base + "/jobs"], "watchName": "firm"}
        monitor = {"startUrls": [site.base + "/"], "monitorName": "firm"}
        first = go("job-postings", **watch), go("change-monitor", **monitor)
        site.answers["/jobs"], site.answers["/2"] = jobs(6), leaf("two, written anew")
        second = go("job-postings", **watch), go("change-monitor", **monitor)
        assert [rec["itemCount"] for rec in (*first, *second)] == [4, 3, 2, 1]
        site.answers["/jobs"] = jobs(9)
        go("job-postings", **watch)
    no_network()
    for rec in (*first, *second, *second):                  # as often as you like
        out = replay(storage, rec["id"])
        assert (out["same"], out["changed"], out["onlyBefore"], out["onlyAfter"]) == (rec["itemCount"], [], 0, 0)
    assert len(storage.kv("watch-firm").get("SEEN")) == 9
