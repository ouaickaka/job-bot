"""Company job boards on Greenhouse, Lever and Ashby (public JSON APIs, no key).

Board kind per company is discovered once and cached in data/ats_slugs.json. Slugs that exist on no board stay None.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import UTC, datetime

from jobbot.contracts import Posting
from jobbot.utilities import config
from jobbot.utilities.http import Gateway

NAME = "ats"
KINDS = ("greenhouse", "lever", "ashby")
DESCRIPTION_LIMIT = 4000
log = logging.getLogger(__name__)


def cache_file():
    return config.DATA_DIR / "ats_slugs.json"


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    path = cache_file()
    cache: dict[str, str | None] = json.loads(path.read_text()) if path.exists() else {}
    slugs = config.COMPANY_SLUGS
    outcomes = await asyncio.gather(*(_company(gateway, slug, [cache[slug]] if slug in cache else list(KINDS)) for slug in slugs))
    postings: list[Posting] = []
    for slug, (kind, jobs) in zip(slugs, outcomes, strict=True):
        if kind:
            cache[slug] = kind
        else:
            cache.setdefault(slug, None)
        postings.extend(jobs)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=1))
    log.info("ats boards: %d jobs from %d companies", len(postings), sum(1 for v in cache.values() if v))
    return postings


async def _company(gateway: Gateway, slug: str, kinds: list[str | None]) -> tuple[str | None, list[Posting]]:
    for kind in kinds:
        if kind is None:
            continue
        try:
            jobs = await _board(gateway, kind, slug)
        except Exception:  # a broken board must not stop the others
            jobs = None
        if jobs is not None:
            return kind, jobs
    return None, []


async def _board(gateway: Gateway, kind: str, slug: str) -> list[Posting] | None:
    if kind == "greenhouse":
        response = await gateway.request(
            "GET",
            f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
            key="boards",
            params={"content": "true"},
            timeout=20,
        )
        if response.status_code != 200:
            return None
        return [
            Posting(
                source=kind,
                ext_id=f"{slug}:{j['id']}",
                title=j["title"],
                company=slug,
                location=(j.get("location") or {}).get("name", ""),
                url=j.get("absolute_url"),
                posted=j.get("updated_at"),
                description=html.unescape(re.sub("<[^>]+>", " ", html.unescape(j.get("content", ""))))[:DESCRIPTION_LIMIT],
                apply_type="greenhouse",
            )
            for j in response.json().get("jobs", [])
        ]
    if kind == "lever":
        response = await gateway.request(
            "GET", f"https://api.lever.co/v0/postings/{slug}", key="boards", params={"mode": "json"}, timeout=20
        )
        if response.status_code != 200 or not isinstance(response.json(), list):
            return None
        return [
            Posting(
                source=kind,
                ext_id=f"{slug}:{j['id']}",
                title=j["text"],
                company=slug,
                location=" / ".join(filter(None, [(j.get("categories") or {}).get("location"), j.get("workplaceType")])),
                url=j.get("hostedUrl"),
                posted=datetime.fromtimestamp(j.get("createdAt", 0) / 1000, UTC).isoformat(),
                description=(j.get("descriptionPlain") or "")[:DESCRIPTION_LIMIT],
                apply_type="lever",
            )
            for j in response.json()
        ]
    # ashby
    response = await gateway.request(
        "GET",
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        key="boards",
        params={"includeCompensation": "true"},
        timeout=20,
    )
    if response.status_code != 200:
        return None
    postings: list[Posting] = []
    for j in response.json().get("jobs", []):
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        postings.append(
            Posting(
                source="ashby",
                ext_id=f"{slug}:{j['id']}",
                title=j["title"],
                company=slug,
                location=" / ".join(filter(None, [j.get("location"), "Remote" if j.get("isRemote") else ""])),
                url=j.get("jobUrl"),
                posted=j.get("publishedAt"),
                salary_text=comp,
                description=(j.get("descriptionPlain") or "")[:DESCRIPTION_LIMIT],
                apply_type="ashby",
            )
        )
    return postings
