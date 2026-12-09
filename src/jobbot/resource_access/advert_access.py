"""ResourceAccess: full advert text per source.

Only fetches when the stored description is too short to screen or match on. Per-source logic (URL shapes, selectors,
external apply routing) stays here.
"""

from __future__ import annotations

import asyncio
import logging
import re

from selectolax.lexbor import LexborHTMLParser

from jobbot.contracts import Advert, StoredJob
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
            description = await _adzuna(gateway, job.url, description)
    except Exception as exc:  # one unreachable advert must not stop the batch
        log.warning("advert %s/%s not fetched: %s", job.source, job.ext_id, exc)
    return Advert(description)


async def _linkedin(gateway: Gateway, ext_id: str, description: str) -> str:
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{ext_id}"
    response = await gateway.request("GET", url, key="linkedin", retries=0, pause_after=1.2, timeout=20)
    if response.status_code == 429:
        await pause(20)
        response = await gateway.request("GET", url, key="linkedin", retries=0, pause_after=1.2, timeout=20)
    if response.status_code >= 400:
        return description
    tree = LexborHTMLParser(response.text)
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
    if response.status_code >= 400:
        return description, None, None
    body = response.json()
    text = LexborHTMLParser(body.get("jobDescription", "")).text(separator=" ", strip=True)
    if len(text) > len(description):
        description = text[:ADVERT_LIMIT]
    external = body.get("externalUrl") or ""
    kind = next((k for k in EXTERNAL_KINDS if k in external), None)
    return description, (external or body.get("jobUrl")), (kind or "reed")


async def _adzuna(gateway: Gateway, url: str, description: str) -> str:
    response = await gateway.request("GET", url, key="adzuna", pause_after=0.8, timeout=20)
    if response.status_code >= 400:
        return description
    tree = LexborHTMLParser(response.text)
    for node in tree.css("script, style, nav, header, footer"):
        node.decompose()
    body = tree.css_first("section.adp-body, .adp-body, main, article") or tree.body
    text = re.sub(r"\s+", " ", body.text(separator=" ", strip=True)) if body else ""
    return text[:ADVERT_LIMIT] if len(text) > len(description) else description
