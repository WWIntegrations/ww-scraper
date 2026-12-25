"""Browser interaction over the DevTools pipe: waitForSelector, allowed actions, screenshots
and PDFs into the key-value store, and "render": "auto". Chrome tests skip without Chrome."""
import base64
import io
import time

import pytest
from PIL import Image
from raw_site import RawSite, answer

from ww_scraper import render
from ww_scraper.actor import InputError, run_actor
from ww_scraper.proxy import UNASKED, FilteringProxy
from ww_scraper.render import (RenderError, find_browser, needs_render, render_page, validate_actions,
                               visible_words)
from ww_scraper.report import build_report

needs_browser = pytest.mark.skipif(find_browser() is None, reason="no Chrome or Chromium installed")


def test_only_the_allowed_actions_pass():
    assert validate_actions([{"click": "#more"}, {"scroll": "bottom"}, {"scroll": 400}, {"wait": 500},
                             {"waitForSelector": ".item"}]) == []
    bad = validate_actions([{"type": "secret"}, {"click": ""}, {"wait": 99999}, {"scroll": -1},
                            {"click": "a", "wait": 1}, "click", {"evaluate": "alert(1)"}])
    assert len(bad) == 7 and "unknown action 'evaluate'" in bad[-1]
    assert validate_actions([{"wait": 1}] * 21)


def test_bad_browser_input_is_refused_before_the_run(storage):
    for bad in ({"browserActions": [{"evaluate": "x"}]}, {"render": "yes"}, {"render": 1},
                {"screenshot": "huge"}):
        with pytest.raises(InputError):
            run_actor("website-content-crawler", dict({"startUrls": ["https://example.org/"]}, **bad), storage)


def test_render_page_refuses_bad_arguments():
    with pytest.raises(RenderError):
        render_page("file:///etc/passwd")
    with pytest.raises(RenderError, match="unknown action"):
        render_page("https://example.org/", actions=[{"evaluate": "1"}])


def test_auto_render_heuristic():
    shell = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    notice = "<html><body><noscript>You need to enable JavaScript to run this app.</noscript><p>x</p></body></html>"
    article = "<html><body><main>" + "<p>word " * 200 + "</main><script>x()</script></body></html>"
    thin = "<html><body><p>Hi</p><script>render()</script></body></html>"
    assert needs_render(shell) and needs_render(notice) and needs_render(thin)
    assert not needs_render(article) and not needs_render("<html><body><p>plain</p></body></html>")
    assert visible_words("<p>a b</p><script>var c = d e f;</script><style>.x{}</style>") == 2


@needs_browser
def test_actions_wait_screenshot_and_pdf(site):
    out = render_page(site.base + "/app", allow_loopback=True, wait_ms=100, wait_for="#more",
                      actions=[{"click": "#more"}, {"waitForSelector": "#extra"}, {"scroll": "bottom"},
                               {"click": "#nothing-here"}],
                      screenshot="fullPage", pdf=True, timeout=60)
    assert "Loaded after a click." in out.html
    assert out.screenshot.startswith(b"\x89PNG") and out.pdf.startswith(b"%PDF-")
    assert out.notes == ["click '#nothing-here': no such element"]
    js = render_page(site.base + "/js", allow_loopback=True, wait_ms=800, timeout=60)
    assert any(d["host"] == "169.254.169.254" for d in js.denied)     # still behind the filtering proxy
    assert 'id="probe">probe refused' in js.html


@needs_browser
def test_crawler_actions_and_the_screenshot_actor(site, storage):
    rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/app"], "maxDepth": 0,
                                                "minIntervalSecs": 0, "waitForSelector": "#more",
                                                "browserActions": [{"click": "#more"}, {"waitForSelector": "#extra"}],
                                                "screenshot": "viewport", "screenshotFormat": "jpeg"},
                    storage, allow_loopback=True)
    assert rec["status"] == "SUCCEEDED", rec.get("statusMessage")
    (item,) = storage.dataset(rec["id"]).items()
    assert "Loaded after a click." in item["markdown"]
    assert item["screenshotKey"].endswith(".jpg") and item["screenshotUrl"].endswith(item["screenshotKey"])
    data, ctype = storage.kv(rec["id"]).get_record(item["screenshotKey"])
    assert data[:2] == b"\xff\xd8" and ctype.startswith("image/jpeg")

    shots = run_actor("screenshot", {"startUrls": [site.base + "/app", site.base + "/about"], "pdf": True,
                                     "fullPage": True, "minIntervalSecs": 0, "waitMillis": 600},
                      storage, allow_loopback=True)
    assert shots["status"] == "SUCCEEDED", shots.get("statusMessage")
    items = storage.dataset(shots["id"]).items()
    assert len(items) == 2 and all(i["screenshotKey"] and i["pdfKey"] for i in items)
    assert storage.kv(shots["id"]).get("OUTPUT") == {"pages": 2, "screenshots": 2, "pdfs": 2, "failed": 0}
    assert set(shots["output"]) == {"items", "files"}
    html = build_report(storage, shots["id"])
    assert html.count('<img class="thumb" alt="screenshot" src="data:image/png;base64,') == 2
    assert all(a.startswith("ww-scraper/") for a in site.agents)


@needs_browser
def test_auto_renders_only_script_built_pages(site, storage):
    rec = run_actor("website-content-crawler", {"startUrls": [site.base + "/app", site.base + "/about"],
                                                "maxDepth": 0, "minIntervalSecs": 0, "render": "auto"},
                    storage, allow_loopback=True)
    assert rec["status"] == "SUCCEEDED"
    by = {i["url"].rsplit("/", 1)[1]: i for i in storage.dataset(rec["id"]).items()}
    assert "built by the app" in by["app"]["markdown"]
    assert rec["stats"]["rendered"] == 1 and rec["stats"]["renderSkipped"] == 1


def test_auto_stops_rendering_a_host_where_it_never_helped():
    from ww_scraper.crawler import FetchResult, PoliteCrawler
    c = PoliteCrawler()
    c.render = "auto"
    shell = FetchResult(url="https://a.example/x", final_url="https://a.example/x", status=200,
                        content_type="text/html", body=b'<div id="root"></div><script></script>')
    assert c._should_render(shell)
    c._auto["a.example"] = (PoliteCrawler.AUTO_PROBE, 0)
    assert not c._should_render(shell) and c.stats["renderSkipped"] == 1
    c._auto["a.example"] = (PoliteCrawler.AUTO_PROBE, 1)
    assert c._should_render(shell)
    c.render = False
    assert not c._should_render(shell)


# --- what pages do in Chrome -------------------------------------------------------------------------

PIXEL = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


def shown(answers: dict, path="/", **options):
    """(what render_page returns, the addresses that were asked for) for pages that a test makes up."""
    with RawSite({k: v if isinstance(v, bytes) or callable(v) else answer(200, v.encode()) for k, v in answers.items()}) as raw:
        return render_page(raw.base + path, allow_loopback=True, **options), list(raw.asked)


def never(site, conn):
    site.drip(conn, b"")


@needs_browser
def test_a_page_that_asks_something_goes_on():
    """An open dialog stops a page. Nothing is ever confirmed."""
    out, _ = shown({"/": "<p id=a>nothing</p><script>alert('hi'); const c = confirm('sure?'), p = prompt('name?', 'x');"
                         "a.textContent = `after ${c} ${p}`</script>"})
    assert "after false null" in out.html


@needs_browser
@pytest.mark.parametrize("script, notes", [
    ("fetch('/slow').catch(() => a.append(' broken off'))", ["something it loads had not ended after 1 s and was broken off"]),
    ("new EventSource('/slow')", []),
    ("setTimeout(() => {while (true) {}}, 900)", ["its scripts did not come to an end and were stopped"])])
def test_a_page_that_never_comes_to_rest(monkeypatch, script, notes):
    """A long poll, a stream of events, a loop: what the page says until then is read."""
    monkeypatch.setattr(render, "STUCK_SECS", 1.0)
    began = time.monotonic()
    out, asked = shown({"/": f"<p id=a>start</p><script>setTimeout(() => a.append(' timer'), 700);{script}</script>",
                        "/slow": never}, timeout=30)
    assert "timer</p>" in out.html and out.notes == notes and time.monotonic() - began < 15
    assert ("/slow" in asked) == ("fetch" in script)


@needs_browser
def test_what_a_page_loads_on_sight_is_there():
    """Nobody scrolls, and yet a list that grows when its end is seen, an image and a counter further down are loaded."""
    out, asked = shown({
        "/": "<p id=n>0</p><div style='height:3000px'></div><p id=s>-</p>"
             "<img loading=lazy src='/far.png' onload=\"this.alt='loaded'\"><script>let k = 0;"
             "new IntersectionObserver(e => {if (e[0].isIntersecting) fetch('/data').then(r => r.text())"
             ".then(t => s.textContent = t)}).observe(s);"
             "const f = () => {n.textContent = ++k; if (k < 3) requestAnimationFrame(f)}; requestAnimationFrame(f)</script>",
        "/data": answer(200, b"seen", "text/plain")})
    assert '<p id="s">seen</p>' in out.html and 'alt="loaded"' in out.html and '<p id="n">3</p>' in out.html
    assert sorted(asked) == ["/", "/data"]          # the image was made here: nobody looks at it


@needs_browser
def test_a_full_picture_has_the_images_further_down():
    rows = "".join(f"<p style='height:700px'>row {i}</p><img loading=lazy width=50 height=50 src='/{i}.png'>" for i in range(12))
    out, asked = shown({"/": rows, **{f"/{i}.png": answer(200, PIXEL, "image/gif") for i in range(12)}},
                       wait_ms=100, screenshot="fullPage")
    assert {f"/{i}.png" for i in range(12)} <= set(asked) and Image.open(io.BytesIO(out.screenshot)).height > 8400


@needs_browser
def test_a_page_that_prints_itself():
    out, _ = shown({"/": "<p id=a>a</p><script>window.print(); a.textContent = 'printed'</script>"}, wait_ms=100, pdf=True)
    assert "printed" in out.html and out.pdf.startswith(b"%PDF-")


@needs_browser
def test_what_nobody_needs_is_not_asked_for():
    """Service workers, beacons, prefetched pages, films, the icon of the page."""
    _, asked = shown({
        "/": "<link rel=prefetch href='/later'><link rel=icon href='/icon.png'><video src='/film.mp4' preload=auto></video>"
             "<a href='/linked' ping='/ping'>x</a><script>navigator.serviceWorker.register('/sw.js');"
             "navigator.sendBeacon('/beacon', 'x'); fetch('/data')</script>"})
    assert sorted(asked) == ["/", "/data"]


@needs_browser
def test_the_browser_calls_nobody_by_itself(monkeypatch):
    """Chrome asks four hosts of its maker for something on every start: none of them is reached."""
    proxies = []

    class Seen(FilteringProxy):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            proxies.append(self)
    monkeypatch.setattr(render, "FilteringProxy", Seen)
    out, _ = shown({"/": "<p>text</p>"})
    assert out.hosts and all(host.startswith("127.0.0.1:") for host in (*out.hosts, *proxies[0].allowed))
    assert out.denied == [] and {entry["reason"] for entry in proxies[0].denied} <= {UNASKED}


@needs_browser
def test_a_page_has_no_say_in_what_is_read_of_it():
    out, _ = shown({"/": "<p>true text</p><script>Object.defineProperty(Element.prototype, 'outerHTML', {get() {return 'LIE'}});"
                         "document.querySelector = window.requestAnimationFrame = () => null</script>"})
    assert "true text" in out.html and "LIE'" in out.html and not out.html.startswith("LIE")


@needs_browser
def test_a_page_that_crashes_the_browser(monkeypatch):
    settle = render._Visit.settle

    def crash(self):
        self.b.post("Page.crash", session=self.session)
        settle(self)
    monkeypatch.setattr(render._Visit, "settle", crash)
    with pytest.raises(RenderError, match="crashed"):
        shown({"/": "<p>text</p>"})
