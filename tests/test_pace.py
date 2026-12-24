"""One pace per host for the whole process, and waits that end when a run is stopped."""
import threading
import time

import pytest

from ww_scraper import compliance
from ww_scraper.actor import Actor, RunAborted, execute_run, prepare_run, run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.compliance import PoliteSession, RateLimiter, pace_key
from ww_scraper.crawler import PoliteCrawler


def test_two_limiters_share_the_slots_of_a_host_but_not_their_intervals():
    a, b = RateLimiter(0.1), RateLimiter(0.3)
    a.wait("h")
    t0 = time.monotonic()
    b.wait("h")                                     # after a's request, at b's own pace
    assert 0.28 <= time.monotonic() - t0 < 0.45
    a.wait("h")
    assert 0.38 <= time.monotonic() - t0 < 0.6
    b.wait("other")
    assert time.monotonic() - t0 < 0.6 and b.interval("h") == 0.3 and a.interval("h") == 0.1


def test_runs_side_by_side_keep_one_pace(site, storage):
    """Four runs on one site: the site sees the pace of one."""
    site.signals = {f"/signals/{i}": ("<main><p>x</p></main>", None, None) for i in range(8)}
    times, real = [], PoliteSession.request

    def request(self, method, url, *args, **kwargs):
        out = real(self, method, url, *args, **kwargs)
        times.append(time.monotonic())
        return out
    try:
        PoliteSession.request = request
        runs = [threading.Thread(target=run_actor, args=("read-page", {
            "startUrls": [f"{site.base}/signals/{2 * i}", f"{site.base}/signals/{2 * i + 1}"], "minIntervalSecs": 0.1}, storage),
            kwargs={"allow_loopback": True}) for i in range(4)]
        for t in runs:
            t.start()
        for t in runs:
            t.join()
    finally:
        PoliteSession.request = real
    assert len(times) == 12 and times[-1] - times[0] >= 1.0         # 4 robots.txt and 8 pages: 11 gaps of 0.1 s


def test_a_pause_the_host_asks_for_holds_every_run():
    busy, other = RateLimiter(0.0), RateLimiter(0.0)
    busy.hold("h", 0.3)
    t0 = time.monotonic()
    other.wait("h")
    assert time.monotonic() - t0 >= 0.28
    busy.hold("h", 0)                               # a shorter one does not cut it


class Stop(BaseException):
    pass


def test_a_stopped_wait_gives_its_slot_back():
    def check():
        if stopped.is_set():
            raise Stop
    stopped, limiter, free = threading.Event(), RateLimiter(30.0, None), RateLimiter(0.05)
    limiter.wait("h")
    limiter.check = check
    threading.Timer(0.2, stopped.set).start()
    t0 = time.monotonic()
    with pytest.raises(Stop):
        limiter.wait("h")                           # would have been 30 seconds
    assert time.monotonic() - t0 < 1.0
    free.wait("h")
    assert time.monotonic() - t0 < 1.2              # the slot 30 seconds away is free again
    with pytest.raises(Stop):
        limiter.wait("new")                         # and nothing more goes out
    assert "new" not in compliance._SLOTS


def test_all_spellings_of_a_host_have_one_pace():
    """A link with a dot at the end of the name, or in capitals, got a pace of its own."""
    for host, same in (("example.com", "Example.COM."), ("127.0.0.1", "127.0.0.1."), ("[::1]", "0:0:0::1"), ("", None)):
        assert pace_key(host) == pace_key(same)
    assert pace_key("example.com") != pace_key("www.example.com")


def test_forgotten_hosts_do_not_pile_up(monkeypatch):
    monkeypatch.setattr(compliance, "MAX_SLOTS", 5)
    long_ago = time.monotonic() - 10_000
    compliance._SLOTS.update({f"old{i}": long_ago for i in range(5)}, recent=time.monotonic())
    RateLimiter(0).wait("new")
    assert set(compliance._SLOTS) == {"recent", "new"}


def run_later(name, input, storage, **kw):
    rec, stop = prepare_run(name, input, storage, options=kw.pop("options", None)), threading.Event()
    out = {}
    t = threading.Thread(target=lambda: out.update(execute_run(rec, storage, allow_loopback=True, abort_event=stop)))
    t.start()
    return rec["id"], stop, t, out


@pytest.mark.parametrize("workers", [1, 3])
def test_a_stopped_run_does_not_wait_for_its_turn_and_loses_no_page(site, storage, workers):
    site.signals = {f"/signals/{i}": (f"<main><p>page {i}</p></main>", None, None) for i in range(3)}
    urls = [f"{site.base}/signals/{i}" for i in range(3)]
    run_id, stop, thread, out = run_later("read-page", {"startUrls": urls, "minIntervalSecs": 5, "maxConcurrency": workers}, storage)
    time.sleep(0.5)
    t0 = time.monotonic()
    stop.set()
    thread.join(10)
    assert time.monotonic() - t0 < 1.5 and out["status"] == "ABORTED"
    assert storage.kv(run_id).get("FAILED_REQUESTS") is None
    compliance._SLOTS.clear()
    rec = run_actor("read-page", {"startUrls": urls, "minIntervalSecs": 0}, storage, run_id=run_id, allow_loopback=True)
    assert rec["status"] == "SUCCEEDED"
    assert sorted(i["markdown"] for i in storage.dataset(run_id).items()) == ["page 0", "page 1", "page 2"]


def test_a_stop_passes_code_that_goes_on_after_errors(site, storage, monkeypatch):
    class Stubborn(Actor):
        name = title = description = "stubborn"

        def run(self, ctx):
            c = ctx.crawler(min_interval=0)
            for _ in range(200):
                try:
                    c.fetch(site.base + "/about")
                    time.sleep(0.02)
                except Exception:  # noqa: BLE001 - what an actor written in a hurry does
                    pass
    monkeypatch.setitem(ACTORS, "stubborn", Stubborn())
    _, stop, thread, out = run_later("stubborn", {}, storage)
    time.sleep(0.2)
    stop.set()
    thread.join(3)
    assert out["status"] == "ABORTED" and out["stats"]["requests"] < 100
    assert not issubclass(RunAborted, Exception)


def test_the_last_request_of_a_budget_still_goes_out(site, storage):
    site.signals = {f"/signals/{i}": (f"<main><p>page {i}</p></main>", None, None) for i in range(5)}
    rec = run_actor("read-page", {"startUrls": [f"{site.base}/signals/{i}" for i in range(5)], "minIntervalSecs": 0}, storage,
                    allow_loopback=True, options={"maxRequests": 3})              # robots.txt is one of them
    assert rec["status"] == "SUCCEEDED" and rec["itemCount"] == 2 and "maxRequests=3" in rec["statusMessage"]


def test_a_busy_host_is_left_alone_for_as_long_as_it_asks(site, storage):
    c = PoliteCrawler(min_interval=0, allow_loopback=True, backoff_base=0.3)
    t0 = time.monotonic()
    assert c.fetch(site.base + "/slow-429").ok
    other = RateLimiter(0)
    assert time.monotonic() - t0 >= 0.3
    other.wait("127.0.0.1")
