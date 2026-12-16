"""ResourceAccess: which application URLs the apply step can route (Greenhouse, Lever, Ashby, Workable, SmartRecruiters).

Pure and stdlib only: it reads URLs, it never fetches them. The hosts mirror the route adapters in applications/ (which
import a browser and so cannot be used from a posting adapter). A posting whose apply link is routable is stored with that
URL as its url and the ATS name as its apply_type, so `jobbot apply` picks the matching route and the selection engine
counts it as a company ATS job.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import parse_qs, urlparse

ATS_HOSTS: dict[str, tuple[str, ...]] = {
    "greenhouse": ("boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io", "grnh.se"),
    "lever": ("jobs.lever.co",),
    "ashby": ("jobs.ashbyhq.com",),
    "workable": ("apply.workable.com",),
    "smartrecruiters": ("jobs.smartrecruiters.com",),
}
GREENHOUSE_EMBED_PARAM = "gh_jid"  # a company's own page that embeds a Greenhouse form
URL = re.compile(r"https?://[^\s<>\"')\]]+")


def ats_kind(url: str | None) -> str | None:
    """The ATS this URL belongs to, or None. Matched on the host (or a subdomain of it), never on a substring."""
    if not url:
        return None
    parts = urlparse(url.strip())
    host = (parts.hostname or "").lower()
    for kind, hosts in ATS_HOSTS.items():
        if any(host == name or host.endswith("." + name) for name in hosts):
            return kind
    if GREENHOUSE_EMBED_PARAM in parse_qs(parts.query):
        return "greenhouse"
    return None


def urls_in(text: str) -> list[str]:
    """http(s) URLs in free text or markdown, in order, without trailing punctuation and without repeats."""
    seen: dict[str, None] = {}
    for match in URL.finditer(text or ""):
        seen.setdefault(match.group(0).rstrip(".,;:!?"), None)
    return list(seen)


def first_routable(urls: Iterable[str]) -> tuple[str, str] | None:
    """(url, ats kind) of the first URL the apply step can route, or None."""
    for url in urls:
        kind = ats_kind(url)
        if kind:
            return url, kind
    return None
