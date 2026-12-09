"""Reed job search API. Needs ~/.config/job-bot/reed containing the API key.

Filters: minimum salary, graduate roles excluded, and postings older than max_age_days dropped.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from jobbot.contracts import Posting
from jobbot.resource_access import raw_store
from jobbot.utilities import config
from jobbot.utilities.config import read_secret
from jobbot.utilities.http import Gateway

NAME = "reed"
API = "https://www.reed.co.uk/api/1.0/search"
log = logging.getLogger(__name__)


def search_params(keyword: str) -> list[dict]:
    """Two searches per keyword: a Wolverhampton radius search and a remote search."""
    return [
        {"keywords": keyword, "locationName": "Wolverhampton", "distanceFromLocation": 40},
        {"keywords": keyword + " remote"},
    ]


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    key = read_secret("reed")
    if key is None:
        log.warning("reed: skipped (no ~/.config/job-bot/reed)")
        return []
    calls = [params for kw in config.SEARCH["keywords"] for params in search_params(kw)]
    pages = await asyncio.gather(*(_search(gateway, key, params, now) for params in calls))
    found: dict[str, Posting] = {}
    for page in pages:  # merged in call order, as before, so later duplicates overwrite earlier ones
        for posting in page:
            found[posting.ext_id] = posting
    log.info("reed: %d", len(found))
    return list(found.values())


async def _search(gateway: Gateway, key: str, params: dict, now: datetime) -> list[Posting]:
    query = {**params, "resultsToTake": 100, "minimumSalary": config.SEARCH["min_salary_gbp"], "graduate": "false"}
    response = await gateway.request("GET", API, key=NAME, params=query, auth=(key, ""), timeout=30)
    raw_store.record("posting", NAME, response.content, ext="json", fetched_at=now, query=query, status=response.status_code)
    if response.status_code >= 400:
        log.warning("reed %s: HTTP %s", params.get("keywords"), response.status_code)
        return []
    return parse_results(response.json(), now)


def parse_recorded(body: bytes, query: dict[str, Any], status: int | None, now: datetime) -> list[Posting]:
    """Replay of a recorded search response (rebuild): the same postings the live call produced."""
    if status is None or status >= 400:
        return []
    return parse_results(json.loads(body), now)


def parse_results(payload: dict[str, Any], now: datetime) -> list[Posting]:
    max_age = config.SEARCH["max_age_days"]
    postings: list[Posting] = []
    for j in payload.get("results", []):
        posted = _parse_date(j.get("date", ""))
        if posted and (now - posted) > timedelta(days=max_age):
            continue
        remote = "remote" in (j.get("jobTitle", "") + j.get("jobDescription", "")).lower()
        postings.append(
            Posting(
                source=NAME,
                ext_id=str(j["jobId"]),
                title=j.get("jobTitle", ""),
                company=j.get("employerName", ""),
                location=j.get("locationName", "") + (" (Remote)" if remote else ""),
                url=j.get("jobUrl"),
                salary_min=j.get("minimumSalary"),
                salary_max=j.get("maximumSalary"),
                posted=posted.isoformat() if posted else None,
                description=html.unescape(j.get("jobDescription", "")),
                apply_type="external",
            )
        )
    return postings


def _parse_date(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%d/%m/%Y").replace(tzinfo=UTC)
    except ValueError:
        return None
