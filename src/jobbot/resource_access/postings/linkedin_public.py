"""LinkedIn's logged-out public job search. No account is used.

Capped on purpose: 2 requests in flight, 1.5 s spacing, a 20 s back-off on HTTP 429, and at most 66 search calls
(11 keywords x 3 locations x 2 pages).
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from urllib.parse import quote

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobbot.contracts import Posting
from jobbot.resource_access import raw_store
from jobbot.utilities import config
from jobbot.utilities.http import Gateway, pause

NAME = "linkedin"
SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LOCATIONS = (
    ("United Kingdom", "&f_WT=2"),
    ("West Midlands, England, United Kingdom", ""),
    ("Manchester, England, United Kingdom", ""),
)
PAGE_STARTS = (0, 25)
PACE_SECONDS = 1.5
RATE_LIMIT_BACKOFF_SECONDS = 20
URN = re.compile(r"(\d{6,})")
log = logging.getLogger(__name__)


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    seconds = config.SEARCH["max_age_days"] * 86400
    calls = [(kw, loc, extra) for kw in config.SEARCH["keywords"] for loc, extra in LOCATIONS]
    pages = await asyncio.gather(*(_combination(gateway, kw, loc, extra, seconds, now) for kw, loc, extra in calls))
    seen: set[str] = set()
    postings: list[Posting] = []
    for cards in pages:
        for jid, posting in cards:
            if jid not in seen:
                seen.add(jid)
                postings.append(posting)
    log.info("linkedin public: %d", len(postings))
    return postings


async def _combination(gateway: Gateway, keyword: str, location: str, extra: str, seconds: int, now: datetime) -> list[tuple[str, Posting]]:
    found: list[tuple[str, Posting]] = []
    for start in PAGE_STARTS:
        url = f"{SEARCH_URL}?keywords={quote(keyword)}&location={quote(location)}&f_TPR=r{seconds}&f_AL=true{extra}&start={start}"
        response = await gateway.request("GET", url, key=NAME, retries=0, pause_after=PACE_SECONDS, timeout=20)
        query = {"keyword": keyword, "location": location, "remote_marker": extra, "start": start, "window_seconds": seconds}
        raw_store.record("posting", NAME, response.content, ext="html", fetched_at=now, query=query, status=response.status_code)
        if response.status_code == 429:
            log.warning("linkedin: rate limited, pausing")
            await pause(RATE_LIMIT_BACKOFF_SECONDS)
            continue
        if response.status_code != 200 or not response.text.strip():
            break
        cards = parse_cards(response.text, extra)
        if not cards:
            break
        found.extend(cards)
    return found


def parse_recorded(body: bytes, query: dict, status: int | None, now: datetime) -> list[Posting]:
    """Replay of one recorded results page: the cards the live call saw, in the same order."""
    if status != 200 or not body.strip():
        return []
    return [posting for _jid, posting in parse_cards(body.decode("utf-8", "replace"), query.get("remote_marker", ""))]


def parse_cards(html: str, remote_marker: str) -> list[tuple[str, Posting]]:
    """Job cards from a search page. Cards without a numeric job URN are skipped."""
    cards: list[tuple[str, Posting]] = []
    for card in LexborHTMLParser(html).css("div.base-card, li"):
        urn = card.attributes.get("data-entity-urn") or _child_attr(card, "[data-entity-urn]", "data-entity-urn")
        match = URN.search(urn or "")
        if not match:
            continue
        jid = match.group(1)
        time_node = card.css_first("time")
        posting = Posting(
            source=NAME,
            ext_id=jid,
            title=_text(card, ".base-search-card__title"),
            company=_text(card, ".base-search-card__subtitle"),
            location=_text(card, ".job-search-card__location") + (" (Remote)" if remote_marker else ""),
            url=f"https://www.linkedin.com/jobs/view/{jid}/",
            posted=time_node.attributes.get("datetime") if time_node else None,
            salary_text=_text(card, ".job-search-card__salary-info"),
            description="",
            apply_type="linkedin_easy_apply",
        )
        cards.append((jid, posting))
    return cards


def _text(node: LexborNode, selector: str) -> str:
    child = node.css_first(selector)
    return child.text(separator=" ", strip=True) if child else ""


def _child_attr(node: LexborNode, selector: str, attribute: str) -> str | None:
    child = node.css_first(selector)
    return child.attributes.get(attribute) if child else None
