"""A mistyped field, actor or command gets the name that was probably meant, and a lone
mistyped command no longer starts a networked media search. Offline."""
import socket

import pytest

from ww_scraper.__main__ import main
from ww_scraper.actor import validate_input
from ww_scraper.actors import ACTORS
from ww_scraper.mcp import MCPServer, ToolError
from ww_scraper.storage import Storage
from ww_scraper.tasks import TaskError, save_task

SCHEMA = {"type": "object", "properties": {"startUrls": {"type": "array"},
                                           "maxPages": {"type": "integer", "default": 10},
                                           "maxDepth": {"type": "integer", "default": 2}}}


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("opened a network connection")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_unknown_field_names_the_field_that_was_meant():
    _, errors = validate_input(SCHEMA, {"maxPage": 5, "max_depth": 1, "StartURLs": []}, lang="en")
    assert "maxPage: unknown field (did you mean maxPages?)" in errors
    assert "max_depth: unknown field (did you mean maxDepth?)" in errors
    assert "StartURLs: unknown field (did you mean startUrls?)" in errors


def test_unknown_field_hint_in_polish_and_no_hint_without_a_close_name():
    _, errors = validate_input(SCHEMA, {"maxPage": 5, "zzz": 1}, lang="pl")
    assert "maxPage: nieznane pole (czy chodziło o maxPages?)" in errors
    assert "zzz: nieznane pole" in errors


def test_a_real_actor_schema_suggests_its_own_field():
    act = ACTORS["website-content-crawler"]
    _, errors = validate_input(act.input_schema, {"startUrls": ["https://e.org/"], "maxPage": 3})
    assert any("did you mean maxPages?" in e for e in errors)


def test_cli_unknown_actor_suggests_the_closest(tmp_path, capsys):
    code = main(["run", "website-crawler", "--storage", str(tmp_path), "--input", "{}"])
    err = capsys.readouterr().err
    assert code == 2 and "did you mean website-content-crawler?" in err


def test_cli_short_name_suggests_actors_that_start_with_it(tmp_path, capsys):
    main(["run", "seo", "--storage", str(tmp_path), "--input", "{}"])
    assert "did you mean seo-audit?" in capsys.readouterr().err


def test_task_and_mcp_and_pipeline_suggest_too(tmp_path):
    with pytest.raises(TaskError, match="did you mean sitemap"):
        save_task(Storage(tmp_path / "s"), "t1", "sitemaps", {})
    srv = MCPServer(Storage(tmp_path / "s"))
    with pytest.raises(ToolError, match="did you mean product-catalog"):
        srv.call_tool("describe_actor", {"name": "product-catalogue"})
    from ww_scraper.actor import run_actor
    rec = run_actor("pipeline", {"steps": [{"actor": "link-checkr", "input": {}}]},
                    storage=Storage(tmp_path / "s"))
    assert rec["status"] == "FAILED" and "did you mean link-checker?" in rec["statusMessage"]


def test_a_lone_mistyped_command_is_not_a_media_search(capsys, no_network):
    code = main(["actor"])
    err = capsys.readouterr().err
    assert code == 2
    assert "unknown command 'actor'" in err and "ww-scraper actors" in err
    assert "--limit" in err                                   # how to search for the word anyway


def test_a_lone_word_far_from_any_command_is_still_a_media_search(monkeypatch, capsys):
    import ww_scraper.__main__ as cli
    seen = []
    monkeypatch.setattr(cli, "search", lambda q, **k: seen.append(q) or [])
    assert main(["lighthouse"]) == 0 and seen == ["lighthouse"]
