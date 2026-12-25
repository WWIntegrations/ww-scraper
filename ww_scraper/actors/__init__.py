"""Registered actors. Each one runs only through RunContext + PoliteCrawler, so every
fetch is robots.txt-checked, rate-limited per host and SSRF-guarded."""
from __future__ import annotations

from .articles import Articles
from .change_monitor import ChangeMonitor
from .contact_details import ContactDetails
from .events import Events
from .extract_fields import ExtractFields
from .feed_reader import FeedReader
from .job_postings import JobPostings
from .lead_list import LeadList
from .link_checker import LinkChecker
from .llms_txt import LlmsTxt
from .media_collector import MediaCollector
from .package_info import PackageInfo
from .pipeline import Pipeline
from .places import Places
from .product_catalog import ProductCatalog
from .read_page import ReadPage
from .robots_audit import RobotsAudit
from .screenshot import Screenshot
from .security_headers import SecurityHeaders
from .seo_audit import SeoAudit
from .sitemap import Sitemap
from .structured_data import StructuredData
from .usage_rights import UsageRights
from .website_content_crawler import WebsiteContentCrawler

ACTORS = {a.name: a for a in (
    WebsiteContentCrawler(), Sitemap(), SeoAudit(), SecurityHeaders(), LlmsTxt(),
    LinkChecker(), MediaCollector(), RobotsAudit(), StructuredData(), ChangeMonitor(),
    FeedReader(), JobPostings(), Places(), ProductCatalog(), ContactDetails(), LeadList(),
    Pipeline(), Articles(), Events(), PackageInfo(), Screenshot(),
    UsageRights(), ExtractFields(), ReadPage(),
)}


BUILTIN = frozenset(ACTORS)


def unknown_actor(name, see: str = "", quote: bool = False) -> str:
    """'unknown actor: X (did you mean Y?)', with an optional pointer to the list. quote
    shows the name as repr() (MCP, where it comes from an agent's call)."""
    from ..actor import closest_names
    near = closest_names(name, ACTORS, parts=True)
    hint = [f"did you mean {near[0]}?"] if near else []
    hint += [see] if see else []
    shown = repr(name) if quote else name
    return f"unknown actor: {shown}" + (f" ({'; '.join(hint)})" if hint else "")


def get_actor(name):
    """Look up by name; a 'user~name' id resolves to 'name'."""
    if not isinstance(name, str):
        return None
    return ACTORS.get(name.split("~")[-1].split("/")[-1])
