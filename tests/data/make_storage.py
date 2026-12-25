"""Makes the storage of one version for tests/test_old_data.py: a few runs, a monitor, a task and, where the
version has them, a page that was read and an archive.

    PYTHONPATH=. python tests/data/make_storage.py tests/data/storage-2.0

A storage is made once, by the code of its version, and never again: it stands for what lies on people's disks.
storage-1.1 comes from the code of the v1.1.0 release and this file."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent.parent))
from raw_site import RawSite, answer                                   # noqa: E402

import ww_scraper                                                      # noqa: E402
from ww_scraper.actor import run_actor                                 # noqa: E402
from ww_scraper.storage import Storage                                 # noqa: E402
from ww_scraper.tasks import save_task                                 # noqa: E402


def page(name, links=""):
    text = f"<title>{name}</title><main><h1>{name}</h1><p>The text of {name}, zażółć.</p>{links}</main>"
    return answer(200, text.encode(), "text/html; charset=utf-8")


LINKS = "<a href='/one'>1</a> <a href='/two?b=2&a=1'>2</a> <a href='/three'>3</a> <a href='/gone'>4</a>"
SITE = {"/": page("Home", LINKS), "/one": page("One"), "/two?a=1&b=2": page("Two"), "/two?b=2&a=1": page("Two"),
        "/three": page("Three"), "/gone": answer(404, b"no")}


def main(out):
    if Path(out).exists():
        sys.exit(f"{out} exists")
    storage, crawl = Storage(out), "website-content-crawler"
    with RawSite(SITE) as raw:
        start = {"startUrls": [raw.base + "/"], "minIntervalSecs": 0}
        runs = [run_actor(crawl, start, storage, allow_loopback=True, options={"datasetName": "kept"}),
                run_actor(crawl, start, storage, allow_loopback=True, options={"maxItems": 2}),
                run_actor("change-monitor", {**start, "monitorName": "mine"}, storage, allow_loopback=True)]
        if ww_scraper.__version__ != "1.1.0":
            from ww_scraper.reading import open_page
            runs.append(run_actor(crawl, start, storage, allow_loopback=True, options={"archive": True}))
            print("page", open_page(storage, raw.base + "/one", allow_loopback=True).handle)
    save_task(storage, "daily", crawl, {**start, "maxPages": 3}, {"timeoutSecs": 60})
    print("made by", ww_scraper.__version__, raw.base, [(r["id"], r["status"], r["itemCount"]) for r in runs])


if __name__ == "__main__":
    main(sys.argv[1])
