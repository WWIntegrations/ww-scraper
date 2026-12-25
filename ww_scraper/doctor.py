"""`ww-scraper doctor`: what this machine can run, before a run finds out.

Every check is local: it reads the environment, imports optional packages, writes and
removes one probe file in the storage directory and asks the browser for its version. It
opens no network connection and prints no secret: tokens, webhook secrets and proxy URLs
are reported as set or not set, extra browser arguments by flag name only, and any
"user:password@" in a reported value is hidden. Text from the environment is made printable
before it reaches the terminal.

Each result is {"name", "status", "detail", "hint"} with status
  ok    works
  warn  works, but something will surprise you
  fail  a run that needs it will fail
  off   an optional part that is not set up
The command exits 1 when any check fails, 0 otherwise.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__
from .storage import ANOTHER_DIR

GIB = 1024 ** 3
LOW_DISK = 1 * GIB
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _version(dist: str) -> str:
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:                    # not installed as a distribution, or broken metadata
        return "?"


# "user:password@" anywhere in a reported value (a proxy or webhook URL, a path someone
# pasted one into); "mailto:me@" is an address, not a credential
_USERINFO = re.compile(r"(?<![^\s/@])([^\s/@:]+):([^\s/@]+)@")


def _hide_userinfo(s: str) -> str:
    return _USERINFO.sub(lambda m: m.group(0) if m.group(1).lower() == "mailto" else "[hidden]@", s)


def _clean(text) -> str:
    s = text if isinstance(text, str) else str(text)
    s = "".join(ch if ch.isprintable() else "?" for ch in s)
    return _hide_userinfo(s)[:300]


def _flag_names(raw: str) -> str:
    """Extra browser arguments by name only: '--proxy-server=...' shows as '--proxy-server',
    a bare value as '<value>'. Values can hold credentials and never reach the report."""
    try:
        args = shlex.split(raw)
    except ValueError:
        return "WW_SCRAPER_CHROME_ARGS cannot be parsed (unbalanced quotes)"
    names = [a.split("=", 1)[0] if a.startswith("-") else "<value>" for a in args]
    shown = ", ".join(names[:20]) + (f" and {len(names) - 20} more" if len(names) > 20 else "")
    return f"{len(args)} extra argument(s) from WW_SCRAPER_CHROME_ARGS: {shown} (values not shown)"


def _result(name, status, detail, hint=""):
    return {"name": name, "status": status, "detail": _clean(detail), "hint": _clean(hint)}


def check_python():
    v = sys.version_info
    text = f"Python {v.major}.{v.minor}.{v.micro}, ww-scraper {__version__}"
    if v < (3, 10):
        return _result("python", "fail", text, "ww-scraper needs Python 3.10 or newer")
    return _result("python", "ok", text)


def check_packages():
    found, missing = [], []
    for mod, dist in (("requests", "requests"), ("PIL", "Pillow")):
        try:
            __import__(mod)
            found.append(f"{dist} {_version(dist)}")
        except ImportError:
            missing.append(dist)
    if missing:
        return _result("packages", "fail", "missing: " + ", ".join(missing),
                       "reinstall: pip install --force-reinstall ww-scraper")
    return _result("packages", "ok", ", ".join(found))


def check_certificates():
    import ssl

    from requests.certs import where
    try:
        n = len(ssl.create_default_context(cafile=where()).get_ca_certs())
    except (OSError, ImportError) as e:
        return _result("certificates", "fail", "the list of certificates this computer trusts cannot be read "
                       f"({getattr(e, 'strerror', None) or type(e).__name__}): no https page can be",
                       "reinstall: pip install --force-reinstall certifi")
    return _result("certificates", "ok", f"trusted certificate authorities: {n}, from certifi {_version('certifi')}")


def check_storage(storage_dir):
    path = Path(storage_dir if storage_dir is not None
                else os.environ.get("WW_SCRAPER_STORAGE_DIR", "storage")).expanduser()
    shown = str(path.resolve())
    probe_dir, note = path, ""
    if not path.exists():
        probe_dir = next((p for p in path.resolve().parents if p.exists()), None)
        note = "will be created on the first run"
        if probe_dir is None or not probe_dir.is_dir():
            return _result("storage", "fail", f"{shown}: no existing parent directory")
    elif not path.is_dir():
        return _result("storage", "fail", f"{shown}: exists and is not a directory")
    try:
        fd, probe = tempfile.mkstemp(prefix=".ww-doctor-", dir=probe_dir)
        os.close(fd)
        os.unlink(probe)
    except OSError as e:
        where = shown if probe_dir == path else f"{probe_dir} (parent of {shown})"
        return _result("storage", "fail", f"{where}: not writable ({e.strerror or e})",
                       f"name one you can write {ANOTHER_DIR}")
    free = shutil.disk_usage(probe_dir).free
    detail = f"{shown}: writable, {free / GIB:.1f} GiB free" + (f", {note}" if note else "")
    if free < LOW_DISK:
        return _result("storage", "warn", detail, "less than 1 GiB free: long crawls and exports may stop")
    return _result("storage", "ok", detail)


def check_browser(timeout: float = 15.0):
    from .render import find_browser
    override = os.environ.get("WW_SCRAPER_CHROME", "")
    path = find_browser()
    if override and path is None:
        return _result("browser", "fail", f"WW_SCRAPER_CHROME is set to {override}, which is not an "
                       "executable file", "point it at Chrome or Chromium, or unset it to search the usual places")
    if path is None:
        return _result("browser", "off", "no Chrome or Chromium found",
                       '"render": true and the screenshot actor need one; install Chrome or set WW_SCRAPER_CHROME')
    try:
        out = subprocess.run([path, "--version"], capture_output=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
        version = (out.stdout or out.stderr).decode("utf-8", "replace").strip().splitlines()
        version = version[0] if version else ""
    except subprocess.TimeoutExpired:
        return _result("browser", "warn", f"{path}: no answer to --version within {timeout:g} s",
                       "rendering may hang; try another binary with WW_SCRAPER_CHROME")
    except OSError as e:
        return _result("browser", "warn", f"{path}: cannot start ({e.strerror or e})")
    extra = os.environ.get("WW_SCRAPER_CHROME_ARGS", "")
    detail = f"{path}: {version or 'started'}" + (f"; {_flag_names(extra)}" if extra.strip() else "")
    return _result("browser", "ok", detail)


def check_osm():
    hint = 'places and lead-list read a local extract (osmFile) with it: pip install "ww-scraper[osm]"'
    try:
        import osmium  # noqa: F401
        have = f"osmium {_version('osmium')}"
    except ImportError:
        have = ""
    root = os.environ.get("WW_SCRAPER_OSM_DIR", "").strip()
    if root:
        p = Path(root).expanduser()
        if not p.is_dir():
            return _result("osm", "fail", f"WW_SCRAPER_OSM_DIR is {root}: not a directory")
        n = sum(1 for f in p.iterdir() if f.name.endswith(".osm.pbf"))
        detail = f"WW_SCRAPER_OSM_DIR {p.resolve()}: {n} .osm.pbf extract(s)"
        if not have:
            return _result("osm", "warn", detail + ", but the osmium package is missing", hint)
        return _result("osm", "ok", f"{have}; {detail}")
    if not have:
        return _result("osm", "off", "osmium not installed", hint)
    return _result("osm", "off", f"{have}; WW_SCRAPER_OSM_DIR not set",
                   "set it to the directory that holds your .osm.pbf extracts")


def check_user_agent():
    from .compliance import USER_AGENT
    if "WW_SCRAPER_CONTACT" in os.environ:
        return _result("user-agent", "ok", USER_AGENT)
    return _result("user-agent", "ok", USER_AGENT,
                   "set WW_SCRAPER_CONTACT to a URL or address where site owners can reach you")


def check_proxy():
    names = list(dict.fromkeys(k.upper() for k in PROXY_VARS if os.environ.get(k)))
    if names:
        return _result("proxy", "warn", f"{', '.join(names)} set and ignored: ww-scraper connects "
                       "directly, so every hop can be checked against private addresses",
                       "on a network that only allows traffic through a proxy, crawls will fail to connect")
    return _result("proxy", "ok", "no proxy variables; direct connections")


def check_api_token():
    if os.environ.get("WW_SCRAPER_API_TOKEN"):
        return _result("api-token", "ok", "WW_SCRAPER_API_TOKEN is set (value not shown)")
    return _result("api-token", "off", "WW_SCRAPER_API_TOKEN not set",
                   "serve makes a random token on each start and prints it")


def check_webhooks():
    hosts = [h.strip().rsplit("@", 1)[-1] for h in os.environ.get("WW_SCRAPER_WEBHOOK_HOSTS", "").split(",")
             if h.strip()]
    secret = bool(os.environ.get("WW_SCRAPER_WEBHOOK_SECRET"))
    if not hosts:
        return _result("webhooks", "off", "WW_SCRAPER_WEBHOOK_HOSTS not set: webhooks are refused")
    shown = ", ".join(hosts[:10]) + (f" and {len(hosts) - 10} more" if len(hosts) > 10 else "")
    if not secret:
        return _result("webhooks", "warn", f"allowed hosts: {shown}; WW_SCRAPER_WEBHOOK_SECRET not set, "
                       "so every webhook is refused", "set a secret; receivers check the HMAC signature with it")
    return _result("webhooks", "ok", f"allowed hosts: {shown}; secret set (value not shown)")


def run_checks(storage_dir=None, browser_timeout: float = 15.0) -> list:
    return [check_python(), check_packages(), check_certificates(), check_storage(storage_dir), check_browser(browser_timeout),
            check_osm(), check_user_agent(), check_proxy(), check_api_token(), check_webhooks()]


def render_text(results) -> str:
    lines = []
    for r in results:
        lines.append(f"{r['status']:5s} {r['name']:12s} {r['detail']}")
        if r["hint"]:
            lines.append(f"{'':18s} {r['hint']}")
    fails = sum(r["status"] == "fail" for r in results)
    warns = sum(r["status"] == "warn" for r in results)
    if fails:
        lines.append(f"{fails} check(s) failed, {warns} warning(s)")
    elif warns:
        lines.append(f"no failures, {warns} warning(s)")
    else:
        lines.append("all checks passed")
    return "\n".join(lines)
