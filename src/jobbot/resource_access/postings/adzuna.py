"""Adzuna search API (UK). Needs ~/.config/job-bot/adzuna.json containing app_id and app_key."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

from jobbot.contracts import Posting
from jobbot.utilities import config
from jobbot.utilities.config import read_secret
from jobbot.utilities.http import Gateway

NAME = "adzuna"
API = "https://api.adzuna.com/v1/api/jobs/gb/search/1"
log = logging.getLogger(__name__)


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    raw = read_secret("adzuna.json")
    if raw is None:
        log.warning("adzuna: skipped (add ~/.config/job-bot/adzuna.json with app_id and app_key)")
        return []
    creds = json.loads(raw)
    pages = await asyncio.gather(*(_search(gateway, creds, kw) for kw in config.SEARCH["keywords"]))
    postings = [posting for page in pages for posting in page]
    log.info("adzuna: %d", len(postings))
    return postings


async def _search(gateway: Gateway, creds: dict, keyword: str) -> list[Posting]:
    response = await gateway.request(
        "GET",
        API,
        key=NAME,
        params={
            "app_id": creds["app_id"],
            "app_key": creds["app_key"],
            "results_per_page": 50,
            "what_phrase": keyword,
            "max_days_old": config.SEARCH["max_age_days"],
            "content-type": "application/json",
        },
        timeout=30,
    )
    if response.status_code >= 400:
        log.warning("adzuna %s: HTTP %s", keyword, response.status_code)
        return []
    return [
        Posting(
            source=NAME,
            ext_id=str(j["id"]),
            title=j.get("title", ""),
            company=(j.get("company") or {}).get("display_name", ""),
            location=(j.get("location") or {}).get("display_name", ""),
            url=j.get("redirect_url"),
            salary_min=j.get("salary_min"),
            salary_max=j.get("salary_max"),
            posted=j.get("created"),
            description=j.get("description", ""),
            apply_type="external",
        )
        for j in response.json().get("results", [])
    ]
