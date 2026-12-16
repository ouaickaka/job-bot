"""Hacker News "Ask HN: Who is hiring?", through the public Algolia HN API (no key, no login).

The monthly thread is posted by the account `whoishiring`. Each top-level comment is one posting, written by the hiring
company in a loose house style: `Company | Role | Location | REMOTE | Salary | https://apply...`. This adapter reads that
header, keeps the comments that mention a configured keyword and are not older than max_age_days, and leaves location and
salary to the filtering engine. When the thread is younger than max_age_days the previous month's thread is read too, as
its late comments are still fresh.

Politeness: one request at a time, 1 s apart, an honest User-Agent, 30 s timeouts. Three calls a run (search, two threads).
An apply link on a supported ATS (see ats_links.py) becomes the posting's url, so `jobbot apply` can route it.
"""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from jobbot.contracts import Posting
from jobbot.resource_access import raw_store
from jobbot.resource_access.ats_links import first_routable, urls_in
from jobbot.resource_access.location_text import is_uk, remote_closed_to_uk
from jobbot.utilities import config
from jobbot.utilities.http import POLITE_USER_AGENT, Gateway

NAME = "hn"
SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
ITEM_URL = "https://hn.algolia.com/api/v1/items/{id}"
THREAD_URL = "https://news.ycombinator.com/item?id={id}"
THREAD_TITLE = re.compile(r"^ask hn: who is hiring\?", re.I)
PACE_SECONDS = 1.0
MAX_THREADS = 2
DESCRIPTION_LIMIT = 4000
HEADER_LIMIT = 400
log = logging.getLogger(__name__)

ROLE_WORD = re.compile(
    r"\b(engineer(ing)?s?|developers?|architects?|scientists?|researchers?|lead|head|managers?|directors?|designers?|analysts?|"
    r"specialists?|consultants?|founders?|cto|devops|sre|product|solutions?|programmers?|strategists?|principal|staff|interns?|"
    r"ai|ml|llm|agentic|agents?|vp|officers?|partners?|associates?|advocates?|evangelists?|mts|member of technical staff)\b",
    re.I,
)
NOT_A_ROLE = re.compile(
    r"^(full[- ]?time|part[- ]?time|contract(or)?|permanent|visa|interns?|onsite|on-site|remote|hybrid|equity|\$|£|€)\b|https?://|www\.|\d[\d,.]*\s?[kK]?\b.*(/|per)",
    re.I,
)
WORK_PATTERN = re.compile(r"\b(hybrid|on-?site|in[- ]person)\b", re.I)
SALARY = re.compile(r"[£$€]\s?\d|\d[\d,.]*\s?[kK]\s?(gbp|usd|eur|£|\$|€)|\d[\d,.]*\s?(gbp|usd|eur)\b", re.I)
HREF = re.compile(r'href="([^"]+)"')


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    threads = await _latest_threads(gateway, now)
    found: dict[str, Posting] = {}
    for story_id, _created in threads:
        response = await _get(gateway, ITEM_URL.format(id=story_id))
        query = {"step": "items", "story_id": story_id}
        raw_store.record("posting", NAME, response.content, ext="json", fetched_at=now, query=query, status=response.status_code)
        if response.status_code >= 400:
            log.warning("hn: thread %s: HTTP %s", story_id, response.status_code)
            continue
        for posting in parse_thread(response.json(), now):
            found.setdefault(posting.ext_id, posting)
    log.info("hn who is hiring: %d keyword matches from %d thread(s)", len(found), len(threads))
    return list(found.values())


async def _get(gateway: Gateway, url: str, **params: Any):
    return await gateway.request(
        "GET", url, key=NAME, params=params or None, pause_after=PACE_SECONDS, timeout=30, headers={"User-Agent": POLITE_USER_AGENT}
    )


async def _latest_threads(gateway: Gateway, now: datetime) -> list[tuple[str, datetime]]:
    params = {"tags": "story,author_whoishiring", "query": "who is hiring", "hitsPerPage": 10}
    response = await _get(gateway, SEARCH_URL, **params)
    query = {"step": "search", **params}
    raw_store.record("posting", NAME, response.content, ext="json", fetched_at=now, query=query, status=response.status_code)
    if response.status_code >= 400:
        log.warning("hn search: HTTP %s", response.status_code)
        return []
    threads = parse_threads(response.json())
    chosen = threads[:1]
    max_age = timedelta(days=config.SEARCH["max_age_days"])
    if len(threads) > 1 and chosen and now - chosen[0][1] <= max_age:
        chosen = threads[:MAX_THREADS]  # a young thread: last month's late comments can still be inside the window
    return chosen


def parse_threads(payload: dict[str, Any]) -> list[tuple[str, datetime]]:
    """(story id, created) of every 'Ask HN: Who is hiring?' hit, newest first. 'Who wants to be hired?' is not one."""
    threads: list[tuple[str, datetime]] = []
    for hit in payload.get("hits", []):
        created = _parse_time(hit.get("created_at", ""))
        if created is not None and THREAD_TITLE.match(hit.get("title") or ""):
            threads.append((str(hit["objectID"]), created))
    return sorted(threads, key=lambda thread: thread[1], reverse=True)


def parse_recorded(body: bytes, query: dict[str, Any], status: int | None, now: datetime) -> list[Posting]:
    """Replay of a recorded thread response (rebuild). The search response holds no postings."""
    if status is None or status >= 400 or query.get("step") != "items":
        return []
    return parse_thread(json.loads(body), now)


def parse_thread(payload: dict[str, Any], now: datetime) -> list[Posting]:
    """One posting per top-level comment that has a `|` header, mentions a keyword and is inside the age window."""
    max_age = timedelta(days=config.SEARCH["max_age_days"])
    keywords = [k.lower() for k in config.SEARCH["keywords"]]
    postings: list[Posting] = []
    for comment in payload.get("children") or []:
        created = _parse_time(comment.get("created_at", ""))
        if created is not None and now - created > max_age:
            continue
        posting = parse_comment(comment, created, keywords)
        if posting is not None:
            postings.append(posting)
    return postings


def parse_comment(comment: dict[str, Any], created: datetime | None, keywords: list[str]) -> Posting | None:
    raw = comment.get("text")
    if not raw or comment.get("id") is None:
        return None
    text = _plain(raw)
    header = text.split("\n", 1)[0][:HEADER_LIMIT]
    segments = [s.strip() for s in header.split("|")]
    if len(segments) < 2 or not segments[0]:
        return None  # not in the house style: no company to read
    if not _mentions(text, keywords):
        return None
    company = _company(segments[0])
    title = _title(segments[1:])
    links = [html.unescape(h) for h in HREF.findall(raw)] + urls_in(text)
    routable = first_routable(links)
    own_item = THREAD_URL.format(id=comment["id"])
    plain_links = [u for u in links if (urlparse(u).hostname or "") != "news.ycombinator.com"]
    url, apply_type = routable if routable else (plain_links[0] if plain_links else own_item, "external")
    salary_segment = next((s for s in segments[1:] if SALARY.search(s)), "")
    return Posting(
        source=NAME,
        ext_id=str(comment["id"]),
        title=title,
        company=company,
        location=_location(segments[1:], header),
        url=url,
        apply_type=apply_type,
        description=text[:DESCRIPTION_LIMIT],
        posted=created.isoformat() if created else None,
        salary_text=salary_segment,
    )


def _plain(markup: str) -> str:
    """HN comment HTML as plain text: <p> and <br> become line breaks, tags go, entities are decoded."""
    text = re.sub(r"<(p|br)\s*/?>", "\n", markup, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return "\n".join(line.strip() for line in html.unescape(text).splitlines() if line.strip())


def _mentions(text: str, keywords: list[str]) -> bool:
    lowered = text.lower()
    return any(re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", lowered) for k in keywords)


def _company(segment: str) -> str:
    name = re.sub(r"\s*\([^)]*\)", "", segment).strip()  # "Shepherd (Series B)" -> "Shepherd"
    return (name or segment)[:80]


def _title(segments: list[str]) -> str:
    """The first segment that reads as a role, else the first that is not obviously something else, else ''."""
    for segment in segments:
        if segment and not SALARY.search(segment) and not NOT_A_ROLE.search(segment) and ROLE_WORD.search(segment):
            return segment[:120]
    for segment in segments:
        if segment and not is_uk(segment) and not SALARY.search(segment) and not NOT_A_ROLE.search(segment):
            return segment[:120]
    return ""


def _location(segments: list[str], header: str) -> str:
    """The UK places, the open remote offers and the work pattern of the header. Remote that is closed to the UK is left out.

    An empty result means the header named no UK place and no remote offer open to the UK; the filter then drops it.
    """
    parts: list[str] = []
    for segment in segments:
        if not segment:
            continue
        lowered = segment.lower()
        if "remote" in lowered:
            if not remote_closed_to_uk(segment, header):
                parts.append(segment)
        elif is_uk(segment) or WORK_PATTERN.fullmatch(segment.strip(" ()")):
            parts.append(segment)
    return " | ".join(dict.fromkeys(parts))[:200]


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
