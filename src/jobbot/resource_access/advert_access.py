"""ResourceAccess: full advert text per source.

Only fetches when the stored description is too short to screen or match on. Per-source logic (URL shapes, selectors,
external apply routing) stays here. Every response is recorded in bronze before it is parsed, and parse_recorded()
applies the same rules to a recorded response, so rebuild reproduces the same descriptions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from jobbot.contracts import Advert, OfflineError, StoredJob
from jobbot.resource_access import raw_store
from jobbot.utilities.config import read_secret
from jobbot.utilities.http import Gateway, pause

ADVERT_LIMIT = 6000
EXTERNAL_KINDS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters")
log = logging.getLogger(__name__)


async def fetch_adverts(gateway: Gateway, jobs: list[StoredJob]) -> list[Advert]:
    return list(await asyncio.gather(*(fetch_advert(gateway, job) for job in jobs)))


async def fetch_advert(gateway: Gateway, job: StoredJob) -> Advert:
    description = job.description
    try:
        if job.source == "linkedin" and len(description) < 200:
            description = await _linkedin(gateway, job.ext_id, description)
        elif job.source == "reed" and len(description) < 1200:
            description, url, apply_type = await _reed(gateway, job.ext_id, description)
            if apply_type is not None:
                return Advert(description, url, apply_type)
        elif job.source == "adzuna" and len(description) < 1200 and job.url:
            description = await _adzuna(gateway, job.url, description, job.ext_id)
    except OfflineError:
        pass  # an offline run keeps the stored description (rebuild has already replayed the recorded adverts)
    except Exception as exc:  # one unreachable advert must not stop the batch
        log.warning("advert %s/%s not fetched: %s", job.source, job.ext_id, exc)
    return Advert(description)


def parse_recorded(source: str, body: bytes, query: dict[str, Any], status: int | None, description: str) -> Advert:
    """Replay of one recorded advert response: the same result fetch_advert gave when it made the call."""
    if status is None or status >= 400:
        return Advert(description)
    text = body.decode("utf-8", "replace")
    if source == "linkedin" and len(description) < 200:
        return Advert(parse_linkedin(text, description))
    if source == "reed" and len(description) < 1200:
        text_out, url, kind = parse_reed(json.loads(text), description)
        return Advert(text_out, url, kind)
    if source == "adzuna" and len(description) < 1200:
        return Advert(parse_adzuna(text, description))
    return Advert(description)


async def _linkedin(gateway: Gateway, ext_id: str, description: str) -> str:
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{ext_id}"
    response = await gateway.request("GET", url, key="linkedin", retries=0, pause_after=1.2, timeout=20)
    _record_advert("linkedin", response, ext_id)
    if response.status_code == 429:
        await pause(20)
        response = await gateway.request("GET", url, key="linkedin", retries=0, pause_after=1.2, timeout=20)
        _record_advert("linkedin", response, ext_id)
    if response.status_code >= 400:
        return description
    return parse_linkedin(response.text, description)


def parse_linkedin(markup: str, description: str) -> str:
    tree = LexborHTMLParser(markup)
    node = tree.css_first(".show-more-less-html__markup, .description__text")
    criteria = " | ".join(li.text(separator=" ", strip=True) for li in tree.css(".description__job-criteria-item"))
    body = node.text(separator=" ", strip=True) if node else ""
    return (body + "\n" + criteria)[:ADVERT_LIMIT]


async def _reed(gateway: Gateway, ext_id: str, description: str) -> tuple[str, str | None, str | None]:
    """Returns (description, external url, apply kind). apply kind is None when Reed could not be asked."""
    key = read_secret("reed")
    if key is None:
        return description, None, None
    response = await gateway.request("GET", f"https://www.reed.co.uk/api/1.0/jobs/{ext_id}", key="reed", auth=(key, ""), timeout=20)
    _record_advert("reed", response, ext_id)
    if response.status_code >= 400:
        return description, None, None
    return parse_reed(response.json(), description)


def parse_reed(body: dict[str, Any], description: str) -> tuple[str, str | None, str]:
    text = LexborHTMLParser(body.get("jobDescription", "")).text(separator=" ", strip=True)
    if len(text) > len(description):
        description = text[:ADVERT_LIMIT]
    external = body.get("externalUrl") or ""
    kind = next((k for k in EXTERNAL_KINDS if k in external), None)
    return description, (external or body.get("jobUrl")), (kind or "reed")


async def _adzuna(gateway: Gateway, url: str, description: str, ext_id: str) -> str:
    response = await gateway.request("GET", url, key="adzuna", pause_after=0.8, timeout=20)
    _record_advert("adzuna", response, ext_id)
    if response.status_code >= 400:
        return description
    return parse_adzuna(response.text, description)


def parse_adzuna(markup: str, description: str) -> str:
    tree = LexborHTMLParser(markup)
    for node in tree.css("script, style, nav, header, footer"):
        node.decompose()
    body = tree.css_first("section.adp-body, .adp-body, main, article") or tree.body
    text = re.sub(r"\s+", " ", body.text(separator=" ", strip=True)) if body else ""
    return text[:ADVERT_LIMIT] if len(text) > len(description) else description


def _record_advert(source: str, response, ext_id: str) -> None:
    """The advert's posting key travels in the query, so replay can find the job it belongs to."""
    raw_store.record("advert", source, response.content, ext="html", query={"ext_id": ext_id}, status=response.status_code)
