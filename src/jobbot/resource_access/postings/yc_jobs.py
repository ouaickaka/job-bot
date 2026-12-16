"""Y Combinator startup jobs (ycombinator.com/jobs), from the site's public pages. No account, no login, no key.

The listing pages /jobs/location/<place> and each job's own page /companies/<company>/jobs/<id> are public and carry their
data as embedded JSON (an Inertia `data-page` attribute). robots.txt allows both (it disallows only /companies?* and
/library?*, and no URL here has a query string). Only applying needs a YC sign-in (workatastartup.com): this adapter
never touches that. Everything it reads, a visitor without an account can read.

Flow: three listing pages (London, United Kingdom, Remote; newest first) give candidates; a candidate is fetched in full only
when its title matches a keyword, it is not older than max_age_days and one of its places is in the UK or remote and open to the UK.
The job page gives the description. An apply link in it on a supported ATS (see ats_links.py) becomes the posting's url.

Politeness: one request at a time, 1.5 s apart, an honest User-Agent, 30 s timeouts, at most MAX_JOBS job pages a run.
"""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from jobbot.contracts import Posting
from jobbot.resource_access import raw_store
from jobbot.resource_access.ats_links import first_routable, urls_in
from jobbot.resource_access.location_text import is_uk, remote_closed_to_uk
from jobbot.utilities import config
from jobbot.utilities.http import POLITE_USER_AGENT, Gateway

NAME = "yc"
SITE = "https://www.ycombinator.com"
LISTINGS = ("/jobs/location/london", "/jobs/location/united-kingdom", "/jobs/location/remote")
PACE_SECONDS = 1.5
MAX_JOBS = 60
DESCRIPTION_LIMIT = 4000
log = logging.getLogger(__name__)

DATA_PAGE = re.compile(r'data-page="([^"]+)"')
TITLE_FALLBACK = re.compile(r"\b(ai|llm|gen ?ai|agent|ml)\b")  # the filtering engine's rule: a title that names the field
RELATIVE = re.compile(r"(?:less than |about |over |almost )?(a|an|\d+) (minute|hour|day|month|year)s?", re.I)
DAYS_PER = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "month": 30, "year": 365}


async def fetch(gateway: Gateway, now: datetime) -> list[Posting]:
    candidates: dict[int, dict[str, Any]] = {}
    for path in LISTINGS:
        response = await _get(gateway, SITE + path)
        query = {"step": "list", "path": path}
        raw_store.record("posting", NAME, response.content, ext="html", fetched_at=now, query=query, status=response.status_code)
        if response.status_code >= 400:
            log.warning("yc %s: HTTP %s", path, response.status_code)
            continue
        for job in listing_jobs(response.text):
            if wanted(job, now):
                candidates.setdefault(job["id"], job)
    found: dict[str, Posting] = {}
    for job_id, job in list(candidates.items())[:MAX_JOBS]:
        response = await _get(gateway, SITE + job["url"])
        query = {"step": "job", "id": job_id}
        raw_store.record("posting", NAME, response.content, ext="html", fetched_at=now, query=query, status=response.status_code)
        if response.status_code >= 400:
            log.warning("yc job %s: HTTP %s", job_id, response.status_code)
            continue
        posting = parse_job_page(response.text, now)
        if posting is not None:
            found.setdefault(posting.ext_id, posting)
    log.info("yc jobs: %d from %d candidates", len(found), len(candidates))
    return list(found.values())


async def _get(gateway: Gateway, url: str):
    return await gateway.request("GET", url, key=NAME, pause_after=PACE_SECONDS, timeout=30, headers={"User-Agent": POLITE_USER_AGENT})


def parse_recorded(body: bytes, query: dict[str, Any], status: int | None, now: datetime) -> list[Posting]:
    """Replay of a recorded job page (rebuild). A listing page holds candidates only, not postings."""
    if status is None or status >= 400 or query.get("step") != "job":
        return []
    posting = parse_job_page(body.decode("utf-8", "replace"), now)
    return [posting] if posting else []


def page_props(markup: str) -> dict[str, Any]:
    match = DATA_PAGE.search(markup)
    if not match:
        return {}
    try:
        return json.loads(html.unescape(match.group(1))).get("props") or {}
    except ValueError:
        return {}


def listing_jobs(markup: str) -> list[dict[str, Any]]:
    return [j for j in page_props(markup).get("jobPostings") or [] if j.get("id") and j.get("url")]


def wanted(job: dict[str, Any], now: datetime) -> bool:
    """The cheap checks on a listing row: title, age, place. The same checks run again on the full job page."""
    return _title_ok(job.get("title", "")) and not _too_old(job.get("createdAt", ""), now) and bool(uk_places(job.get("location", "")))


def parse_job_page(markup: str, now: datetime) -> Posting | None:
    props = page_props(markup)
    job = props.get("job") or {}
    if not job.get("id") or not wanted(job, now):
        return None
    company = props.get("company") or {}
    description = _description(job, company)
    routable = first_routable(urls_in(job.get("description", "")))
    url, apply_type = routable or (SITE + job["url"], "external")
    posted = _posted(job.get("createdAt", ""), now)
    return Posting(
        source=NAME,
        ext_id=str(job["id"]),
        title=job.get("title", ""),
        company=job.get("companyName") or company.get("name", ""),
        location=" / ".join(uk_places(job.get("location", ""))),
        url=url,
        apply_type=apply_type,
        description=description[:DESCRIPTION_LIMIT],
        posted=posted.isoformat() if posted else None,
        salary_text=job.get("salaryRange") or "",
    )


def uk_places(location: str) -> list[str]:
    """The places of a YC location string ('London, England, GB / Remote (US)') that suit a UK search, 'GB' read as 'UK'.

    A UK place stays; 'Remote' stays unless it names only other regions; every other place goes.
    """
    kept: list[str] = []
    for place in (p.strip() for p in re.sub(r"\bGB\b", "UK", location or "").split("/")):
        if not place:
            continue
        if place.lower().startswith("remote"):
            if not remote_closed_to_uk(place):
                kept.append(place)
        elif is_uk(place):
            kept.append(place)
    return kept


def _title_ok(title: str) -> bool:
    lowered = title.lower()
    keywords = [k.lower() for k in config.SEARCH["keywords"]]
    if any(word in lowered for word in config.SEARCH["exclude_title_words"]):
        return False
    return any(k in lowered for k in keywords) or TITLE_FALLBACK.search(lowered) is not None


def _age(created: str) -> timedelta | None:
    """'2 days', 'about 1 month', 'over 7 years' (date-fns wording on the site) as a duration, or None when unreadable."""
    match = RELATIVE.fullmatch(created.strip()) if created else None
    if not match:
        return None
    count = 1 if match.group(1).lower() in ("a", "an") else int(match.group(1))
    return timedelta(days=count * DAYS_PER[match.group(2).lower()])


def _too_old(created: str, now: datetime) -> bool:
    age = _age(created)
    return age is not None and age > timedelta(days=config.SEARCH["max_age_days"])


def _posted(created: str, now: datetime) -> datetime | None:
    age = _age(created)
    return now - age if age is not None else None


def _description(job: dict[str, Any], company: dict[str, Any]) -> str:
    facts = [
        f"{job.get('companyName') or company.get('name', '')} (Y Combinator {job.get('companyBatchName') or company.get('batch_name')})",
        company.get("one_liner") or job.get("companyOneLiner") or "",
        f"Type: {job['type']}" if job.get("type") else "",
        f"Experience: {job['minExperience']}" if job.get("minExperience") else "",
        f"Visa: {job['visa']}" if job.get("visa") else "",
        f"Skills: {', '.join(job['skills'])}" if job.get("skills") else "",
    ]
    return "\n".join(line for line in facts if line.strip()) + "\n\n" + (job.get("description") or "")
