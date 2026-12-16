"""ResourceAccess: from an aggregator advert to the employer's own apply address.

Adzuna and Jooble list adverts whose `url` is the aggregator's page, not the employer's form. This module follows the link
the way a visitor's browser would, with the shared HTTP client: the aggregator page, its apply link (Adzuna `/jobs/land/ad/`,
Jooble `/away/`), then each redirect, one request at a time and paced per aggregator. It stops at the first page that does
not redirect, or at HOP_LIMIT. Whether the address it ends on has an application route is not decided here: that is
`application_access.select_route`, which reads the stored address.

It never tries to get past a bot check. A bot challenge or CAPTCHA (AWS WAF, Cloudflare), a 403 or a 429 ends the attempt
with status `blocked`; the manager retries it after a while. Every attempt is recorded in bronze (kind `apply_link`), so
`rebuild` can restore the resolved addresses offline (parse_recorded).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser

from jobbot.contracts import LinkResolution, OfflineError, StoredJob
from jobbot.resource_access import raw_store
from jobbot.utilities.http import Gateway

KIND = "apply_link"
# Aggregator source -> (host suffixes of its own pages, a fragment of the href that is its apply link).
AGGREGATORS: dict[str, tuple[tuple[str, ...], str]] = {
    "adzuna": (("adzuna.co.uk", "adzuna.com"), "/jobs/land/ad/"),
    "jooble": (("jooble.org",), "/away/"),
}
HOP_LIMIT = 6
PACE_SECONDS = 1.5  # one request at a time per aggregator, and this long between two
TIMEOUT_SECONDS = 20
REDIRECTS = frozenset({301, 302, 303, 307, 308})
GONE = frozenset({404, 410})
BLOCK_STATUSES = frozenset({202, 403, 429})
META_REFRESH = re.compile(r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["'][^"']*url=([^"'>\s]+)""", re.I)
log = logging.getLogger(__name__)


def is_aggregator(source: str) -> bool:
    return source in AGGREGATORS


def _on_aggregator(url: str, source: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in AGGREGATORS[source][0])


def _key(url: str, source: str) -> str:
    """The gateway key of a request: aggregator pages are one at a time, anything else is the employer's side."""
    return f"{source}_apply" if _on_aggregator(url, source) else "employer"


def apply_link_in(markup: str, base: str, source: str) -> str | None:
    """The aggregator's own apply link on its advert page, as an absolute address."""
    fragment = AGGREGATORS[source][1]
    for node in LexborHTMLParser(markup).css("a[href]"):
        href = unescape(node.attributes.get("href") or "")
        if fragment in href:
            return urljoin(base, href)
    return None


def _challenge(response: Any) -> bool:
    return (
        response.status_code in BLOCK_STATUSES
        or "x-amzn-waf-action" in response.headers
        or response.headers.get("cf-mitigated") == "challenge"
    )


async def resolve(gateway: Gateway, job: StoredJob, now: datetime | None = None) -> LinkResolution:
    """Follow one aggregator job's link and record the attempt in bronze. Raises OfflineError on an offline run."""
    when = now or datetime.now(UTC)
    result = await _follow(gateway, job)
    body = {"source": job.source, "ext_id": job.ext_id, "status": result.status, "url": result.url}
    body |= {"chain": result.chain, "note": result.note}
    raw_store.record(
        KIND, job.source, raw_store.canonical_json(body), ext="json", fetched_at=when, query={"ext_id": job.ext_id, "at": when.isoformat()}
    )
    log.info("apply link %s:%s -> %s %s", job.source, job.ext_id, result.status, result.url or result.note)
    return result


def parse_recorded(body: bytes) -> LinkResolution:
    """Replay of one recorded attempt: the same result resolve() returned."""
    data = json.loads(body)
    return LinkResolution(status=data["status"], url=data.get("url"), chain=list(data.get("chain") or []), note=data.get("note", ""))


async def _follow(gateway: Gateway, job: StoredJob) -> LinkResolution:
    source = job.source
    if not is_aggregator(source) or not job.url or not _on_aggregator(job.url, source):
        return LinkResolution("no_link", note="not an aggregator address")
    chain: list[str] = []
    current = job.url
    landed: str | None = None  # an address a redirect pointed off the aggregator: known even if the employer's page refuses us
    for _ in range(HOP_LIMIT):
        if current in chain:
            return LinkResolution("error", chain=chain, note="redirect loop")
        chain.append(current)
        on_aggregator = _on_aggregator(current, source)
        try:
            response = await gateway.request(
                "GET",
                current,
                key=_key(current, source),
                retries=1,
                pause_after=PACE_SECONDS if on_aggregator else 0.0,
                timeout=TIMEOUT_SECONDS,
                follow_redirects=False,
            )
        except OfflineError:
            raise
        except Exception as exc:  # a transport failure on one job must not stop the batch
            if landed:
                return LinkResolution("resolved", landed, chain, "employer page not fetched")
            return LinkResolution("error", chain=chain, note=f"{type(exc).__name__}"[:80])
        if not on_aggregator and landed and (response.status_code >= 400):
            return LinkResolution("resolved", landed, chain, f"employer page answered HTTP {response.status_code}")
        if _challenge(response):
            return LinkResolution("blocked", chain=chain, note=f"HTTP {response.status_code} bot check on {urlparse(current).hostname}")
        if response.status_code in REDIRECTS and response.headers.get("location"):
            current = urljoin(current, response.headers["location"])
            if not _on_aggregator(current, source):
                landed = current
            continue
        if response.status_code in GONE:
            return LinkResolution("gone", chain=chain, note=f"HTTP {response.status_code}")
        if response.status_code >= 400:
            return LinkResolution("error", chain=chain, note=f"HTTP {response.status_code}")
        # a 200 page
        if not on_aggregator:
            refresh = META_REFRESH.search(response.text[:4000])
            if refresh:
                current = urljoin(current, unescape(refresh.group(1)))
                landed = current if not _on_aggregator(current, source) else landed
                continue
            return LinkResolution("resolved", current, chain)
        link = apply_link_in(response.text, current, source)
        if link is None or link == current:
            return LinkResolution("no_link", chain=chain, note="no apply link on the page")
        current = link
    return LinkResolution("error", chain=chain, note="too many redirects")
