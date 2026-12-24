"""Shared fixtures. Everything runs offline against the bundled 127.0.0.1 test site;
loopback access is enabled only through the explicit allow_loopback test switch."""
from pathlib import Path

import pytest

from ww_scraper.storage import Storage
from ww_scraper.testsite import TestSite


@pytest.fixture(scope="session")
def _site():
    site = TestSite().start()
    yield site
    site.stop()


@pytest.fixture
def site(_site):
    _site.reset()
    return _site


@pytest.fixture(autouse=True)
def _own_pace():
    """The runs of a process share one pace per host; tests must not wait for each other."""
    from ww_scraper import compliance
    compliance._SLOTS.clear()
    compliance._PAUSES.clear()


@pytest.fixture
def quick(monkeypatch):
    """No second of waiting between two requests to this computer, where a test does not say how long it is."""
    from ww_scraper.actor import MIN_INTERVAL
    monkeypatch.setitem(MIN_INTERVAL, "default", 0)


@pytest.fixture
def unhurried(monkeypatch):
    """The usual second between robots.txt and the page, in a module that is quick otherwise."""
    from ww_scraper.actor import MIN_INTERVAL
    monkeypatch.setitem(MIN_INTERVAL, "default", 1.0)


@pytest.fixture
def authority(monkeypatch):
    """The list of certificates this computer trusts is ours: one that signs nothing."""
    path = str(Path(__file__).parent / "data" / "ca.crt")
    monkeypatch.setattr("requests.adapters.DEFAULT_CA_BUNDLE_PATH", path)
    monkeypatch.setattr("requests.certs.where", lambda: path)


def undeclared(schema, value, path="") -> set:
    """The fields of an item that its schema does not name."""
    out = set()
    if isinstance(value, dict) and "properties" in schema:
        for name, part in value.items():
            known = schema["properties"].get(name)
            out |= {f"{path}.{name}"} if known is None else undeclared(known, part, f"{path}.{name}")
    elif isinstance(value, list):
        for part in value:
            out |= undeclared(schema.get("items", {}), part, path + "[]")
    return out


@pytest.fixture(autouse=True)
def _items_are_described(monkeypatch):
    """What an actor stores is described in its schema: programs and models read it there. Checked for every
    item that a built-in actor stores in any test."""
    from ww_scraper.actor import RunContext
    push, strays = RunContext.push_data, set()

    def watched(self, items):
        ours = type(self.actor).__module__.startswith("ww_scraper.")
        if ours and self.actor.name != "pipeline":              # it stores the items of its last step
            for item in [items] if isinstance(items, dict) else items:
                strays.update(self.actor.name + name for name in undeclared(self.actor.dataset_schema["fields"], item))
        return push(self, items)
    monkeypatch.setattr(RunContext, "push_data", watched)
    yield
    assert not strays, "stored, but not described in dataset_schema"


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "storage")


@pytest.fixture
def crawler(storage):
    from ww_scraper.crawler import PoliteCrawler
    return PoliteCrawler(min_interval=0, allow_loopback=True, backoff_base=0.05, max_backoff=5)
