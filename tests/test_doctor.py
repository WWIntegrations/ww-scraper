"""`ww-scraper doctor`: what this machine can run, checked without touching the network. Offline."""
import json
import os
import socket
import stat
import sys

import pytest

from ww_scraper import doctor
from ww_scraper.__main__ import main
from ww_scraper.actor import run_actor

ENV = ("WW_SCRAPER_CHROME", "WW_SCRAPER_OSM_DIR", "WW_SCRAPER_API_TOKEN", "WW_SCRAPER_WEBHOOK_HOSTS",
       "WW_SCRAPER_WEBHOOK_SECRET", "WW_SCRAPER_CHROME_ARGS", "HTTP_PROXY", "HTTPS_PROXY",
       "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path, authority):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    fake = tmp_path / "chrome"
    fake.write_text("#!/bin/sh\necho 'Chromium 140.0.7339.0'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("WW_SCRAPER_CHROME", str(fake))


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("doctor opened a network connection")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def by_name(results):
    return {r["name"]: r for r in results}


def run_cli(capsys, *args):
    code = main(["doctor", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_healthy_machine_exits_zero_and_names_every_check(tmp_path, capsys, no_network):
    code, out, _ = run_cli(capsys, "--json", "--storage", str(tmp_path / "storage"))
    assert code == 0
    got = by_name(json.loads(out))
    for name in ("python", "packages", "certificates", "storage", "browser", "osm", "user-agent", "proxy", "api-token",
                 "webhooks"):
        assert name in got, name
    assert got["python"]["status"] == "ok" and got["certificates"]["detail"].startswith("trusted certificate authorities: 1,")
    assert got["storage"]["status"] == "ok" and "will be created" in got["storage"]["detail"]
    assert got["browser"]["status"] == "ok" and "Chromium 140.0.7339.0" in got["browser"]["detail"]
    assert all(r["status"] in ("ok", "warn", "fail", "off") for r in got.values())


def test_text_report_one_line_per_check(tmp_path, capsys):
    code, out, _ = run_cli(capsys, "--storage", str(tmp_path))
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert code == 0
    assert any(ln.startswith("ok") and "browser" in ln for ln in lines)
    assert lines[-1].startswith(("all checks passed", "no failures"))


def test_certificates_that_cannot_be_read_are_named_here_and_by_a_run(monkeypatch, tmp_path, capsys, storage):
    """Every https page of such a computer said "internal error: OSError"."""
    gone = str(tmp_path / "gone.crt")
    monkeypatch.setattr("requests.adapters.DEFAULT_CA_BUNDLE_PATH", gone)
    monkeypatch.setattr("requests.certs.where", lambda: gone)
    code, out, _ = run_cli(capsys, "--storage", str(tmp_path))
    assert code == 1 and "fail  certificates the list of certificates this computer trusts cannot be read (No such file" in out
    with socket.create_server(("127.0.0.1", 0)) as server:
        rec = run_actor("read-page", {"startUrls": [f"https://127.0.0.1:{server.getsockname()[1]}/"]}, storage, allow_loopback=True)
    reason = storage.kv(rec["id"]).get("FAILED_REQUESTS")[0]["reason"]
    assert "certificates this computer trusts cannot be read" in reason and str(tmp_path) not in reason


def test_a_chrome_override_that_points_nowhere_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WW_SCRAPER_CHROME", str(tmp_path / "missing-chrome"))
    code, out, _ = run_cli(capsys, "--json", "--storage", str(tmp_path))
    b = by_name(json.loads(out))["browser"]
    assert code == 1 and b["status"] == "fail"
    assert "WW_SCRAPER_CHROME" in b["detail"] and "missing-chrome" in b["detail"]


def test_a_browser_that_does_not_answer_is_a_warning_not_a_hang(monkeypatch, tmp_path):
    slow = tmp_path / "slow-chrome"
    slow.write_text("#!/bin/sh\nsleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setenv("WW_SCRAPER_CHROME", str(slow))
    import time
    t0 = time.monotonic()
    b = by_name(doctor.run_checks(storage_dir=tmp_path, browser_timeout=0.5))["browser"]
    assert b["status"] == "warn" and time.monotonic() - t0 < 10


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_storage_that_cannot_be_written_fails(tmp_path, capsys):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        code, out, _ = run_cli(capsys, "--json", "--storage", str(locked))
    finally:
        locked.chmod(0o755)
    s = by_name(json.loads(out))["storage"]
    assert code == 1 and s["status"] == "fail" and "not writable" in s["detail"]
    assert list(locked.iterdir()) == []                      # the probe left nothing behind


def test_environment_proxies_are_reported_as_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("HTTPS_PROXY", "http://corp-proxy:3128")
    p = by_name(doctor.run_checks(storage_dir=tmp_path))["proxy"]
    assert p["status"] == "warn" and "HTTPS_PROXY" in p["detail"] and "ignored" in p["detail"]


def test_webhook_hosts_without_a_secret_warn(monkeypatch, tmp_path):
    monkeypatch.setenv("WW_SCRAPER_WEBHOOK_HOSTS", "hooks.example.com")
    w = by_name(doctor.run_checks(storage_dir=tmp_path))["webhooks"]
    assert w["status"] == "warn" and "WW_SCRAPER_WEBHOOK_SECRET" in w["detail"]


def test_osm_without_osmium_or_with_a_missing_directory(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "osmium", None)                 # import fails
    o = by_name(doctor.run_checks(storage_dir=tmp_path))["osm"]
    assert o["status"] == "off" and "ww-scraper[osm]" in o["hint"]
    monkeypatch.setenv("WW_SCRAPER_OSM_DIR", str(tmp_path / "nope"))
    o = by_name(doctor.run_checks(storage_dir=tmp_path))["osm"]
    assert o["status"] == "fail" and "not a directory" in o["detail"]


def test_secrets_are_never_printed(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WW_SCRAPER_API_TOKEN", "tok-SECRET-123456")
    monkeypatch.setenv("WW_SCRAPER_WEBHOOK_HOSTS", "hooks.example.com")
    monkeypatch.setenv("WW_SCRAPER_WEBHOOK_SECRET", "hmac-SECRET-abcdef")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:proxy-SECRET-pw@corp:3128")
    for args in (["--json"], []):
        _, out, err = run_cli(capsys, *args, "--storage", str(tmp_path))
        assert "SECRET" not in out + err


def test_control_characters_from_the_environment_do_not_reach_the_terminal(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WW_SCRAPER_OSM_DIR", "/x\x1b[2J‮gpj.exe")
    monkeypatch.setenv("WW_SCRAPER_CHROME_ARGS", "--flag\x07\x1b]0;title\x07")
    _, out, err = run_cli(capsys, "--storage", str(tmp_path))
    for bad in ("\x1b", "‮", "\x07"):
        assert bad not in out + err


def test_chrome_arguments_show_flag_names_only(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WW_SCRAPER_CHROME_ARGS",
                       "--proxy-server=http://user:pass-SECRET@corp:3128 --auth-token=tok-SECRET-9 "
                       "--no-sandbox raw-SECRET-value")
    for args in (["--json"], []):
        _, out, err = run_cli(capsys, *args, "--storage", str(tmp_path))
        assert "SECRET" not in out + err and "user:pass" not in out + err
        assert "--proxy-server" in out and "--no-sandbox" in out and "4 extra argument" in out


def test_userinfo_in_any_reported_value_is_hidden(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WW_SCRAPER_WEBHOOK_HOSTS", "user:pw-PWLEAK@hooks.example.com")
    monkeypatch.setenv("WW_SCRAPER_OSM_DIR", str(tmp_path / "https:" / "u:PWLEAK@h"))
    monkeypatch.setenv("WW_SCRAPER_CHROME", "/opt/https://u:PWLEAK@x/chrome")
    for args in (["--json"], []):
        _, out, err = run_cli(capsys, *args, "--storage", str(tmp_path))
        assert "PWLEAK" not in out + err
