"""The whole page instead of its main content, for those who ask: menus, comments and customer reviews are text of a page
too, and a quote from a review stands on it. In a crawl, in the library, in the MCP tools and on the command line."""
import json

import pytest
from raw_site import KeptAlive, answer

from ww_scraper.__main__ import main
from ww_scraper.actor import run_actor
from ww_scraper.actors import ACTORS
from ww_scraper.mcp import MCPServer
from ww_scraper.reading import PageError, open_page

SAID = "The switch of the lamp broke after two weeks."
PAGE = (f"<title>Oak lamp</title><nav><a href='/'>Home</a></nav><main><h1>Oak lamp</h1><p>{'It is made of oak. ' * 12}</p>"
        f"<section id=reviews><h2>Reviews</h2><p>{SAID}</p><p style='display:none'>Buy ten.</p></section></main>"
        "<footer>Imprint</footer>").encode()


@pytest.fixture
def shop():
    with KeptAlive({"/": [answer(body=PAGE)], "/robots.txt": [answer(404, b"")]}) as site:
        yield site


@pytest.mark.parametrize("actor", ["website-content-crawler", "read-page"])
def test_a_crawl_stores_the_whole_page(shop, storage, actor):
    inp = {"startUrls": [shop.base + "/"], "minIntervalSecs": 0}
    items = {}
    for whole in (False, True):
        rec = run_actor(actor, {**inp, "wholePage": whole}, storage, allow_loopback=True)
        [items[whole]] = storage.dataset(rec["id"]).items()
    assert SAID not in items[False]["markdown"] and "wholePage" not in items[False] and "hiddenText" not in items[False]
    text = items[True]["markdown"]
    assert text.startswith("[Home]") and SAID in text and text.endswith("Imprint") and items[True]["wholePage"] is True
    assert items[True]["hiddenText"] == "Buy ten."                  # still no statement of the page


def test_both_kinds_of_copies_are_kept(shop, storage):
    url = shop.base + "/"
    main_text = open_page(storage, url, allow_loopback=True)
    whole = open_page(storage, url, allow_loopback=True, whole=True)
    assert "wholePage" not in main_text.about() and whole.about()["wholePage"] is True
    assert [q["match"] for q in main_text.check([SAID])["quotes"]] == ["none"] and whole.check([SAID])["allFound"]
    assert "wholePage" in main_text.check([SAID])["hint"] and "hint" not in main_text.check(["Oak lamp"])
    assert "hint" not in whole.check(["Not there at all."])
    assert open_page(storage, url, allow_loopback=True).handle == main_text.handle
    assert open_page(storage, url, allow_loopback=True, whole=True).handle == whole.handle
    assert open_page(storage, whole.handle, whole=True).text == whole.text
    with pytest.raises(PageError, match="give its address"):
        open_page(storage, main_text.handle, whole=True)


def test_an_agent_asks_for_it(shop, storage):
    server = MCPServer(storage)
    server.launcher.allow_loopback = True

    def call(tool, **args):
        return server.call_tool(tool, args)
    got = call("check_quotes", page=shop.base + "/", quotes=[SAID])
    assert got["allFound"] is False and "wholePage" in got["hint"]
    got = call("check_quotes", page=shop.base + "/", quotes=[SAID], wholePage=True)
    assert got["allFound"] is True and got["wholePage"] is True
    got = call("read_page", page=shop.base + "/", wholePage=True)
    assert SAID in got["text"] and "Buy ten" not in json.dumps(got) and got["hiddenChars"] == 8


def test_on_the_command_line(shop, storage, capsys, monkeypatch):
    fields = ACTORS["read-page"].input_schema["properties"]
    monkeypatch.setitem(fields, "minIntervalSecs", dict(fields["minIntervalSecs"], default=0))
    args = ["read", shop.base + "/", "--allow-loopback", "--storage", str(storage.root)]
    assert main(args) == 0 and SAID not in capsys.readouterr().out
    assert main([*args, "--whole-page"]) == 0 and SAID in capsys.readouterr().out
    assert main([*args, "--quote", SAID]) == 1
    out, err = capsys.readouterr()
    assert out.startswith("none") and "--whole-page" in err
    assert main([*args, "--whole-page", "--quote", SAID]) == 0
