"""Jooble REST API (search only). Needs ~/.config/job-bot/jooble containing the API key.

The free key allows 100 requests a day; this adapter makes 2 per keyword (about 22).
US locations are dropped. Two searches per keyword: Wolverhampton with a 40 km radius, and UK remote.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from jobbot.contracts import Posting
from jobbot.resource_access import raw_store
from jobbot.utilities import config
from jobbot.utilities.config import read_secret
from jobbot.utilities.http import Gateway

NAME = "jooble"
API = "https://jooble.org/api/{key}"
US_LOCATION = re.compile(r",\s*(AL|USA|US|United States)\b")
LOCATIONS = (
    ("Wolverhampton, United Kingdom", "40", ""),
    ("United Kingdom", None, " remote"),
)
log = logging.getLogger(__name__)


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    key = read_secret("jooble")
    if key is None:
        log.warning("jooble: skipped (no ~/.config/job-bot/jooble)")
        return []
    since = (now - timedelta(days=config.SEARCH["max_age_days"])).strftime("%Y-%m-%d")
    calls = [(kw, loc, radius, extra) for kw in config.SEARCH["keywords"] for loc, radius, extra in LOCATIONS]
    pages = await asyncio.gather(*(_search(gateway, key, since, now, *call) for call in calls))
    found: dict[str, Posting] = {}
    for page in pages:
        for posting in page:
            found[posting.ext_id] = posting
    log.info("jooble: %d", len(found))
    return list(found.values())


async def _search(
    gateway: Gateway, key: str, since: str, now: datetime, keyword: str, location: str, radius: str | None, extra: str
) -> list[Posting]:
    body: dict[str, str] = {"keywords": keyword + extra, "location": location, "datecreatedfrom": since, "page": "1"}
    if radius:
        body["radius"] = radius
    # The key is part of the URL, so the bronze record keeps only the request body.
    response = await gateway.request("POST", API.format(key=key), key=NAME, json=body, timeout=30)
    raw_store.record("posting", NAME, response.content, ext="json", fetched_at=now, query=body, status=response.status_code)
    if response.status_code >= 400:
        log.warning("jooble %s: HTTP %s", keyword, response.status_code)
        return []
    return parse_results(response.json())


def parse_recorded(body: bytes, query: dict[str, Any], status: int | None, now: datetime) -> list[Posting]:
    if status is None or status >= 400:
        return []
    return parse_results(json.loads(body))


def parse_results(payload: dict[str, Any]) -> list[Posting]:
    postings: list[Posting] = []
    for j in payload.get("jobs", []):
        if US_LOCATION.search(j.get("location", "")):
            continue
        remote = "remote" in (j.get("title", "") + j.get("snippet", "") + j.get("type", "")).lower()
        postings.append(
            Posting(
                source=NAME,
                ext_id=str(j.get("id")),
                title=html.unescape(j.get("title", "")),
                company=j.get("company", ""),
                location=j.get("location", "") + (" (Remote)" if remote else ""),
                url=j.get("link"),
                salary_text=j.get("salary", ""),
                posted=j.get("updated"),
                description=html.unescape(re.sub("<[^>]+>", " ", j.get("snippet", ""))),
                apply_type="external",
            )
        )
    return postings
