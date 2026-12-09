"""Engine: which postings pass (title, location, salary) and how they score. Pure: no I/O.

The weights below are policy and change often; they live here so a change touches one file.
"""

from __future__ import annotations

import re

from jobbot.contracts import Assessment, Posting, StoredJob, is_applied
from jobbot.utilities import config

UK_MARKERS = (
    "uk", "united kingdom", "england", "scotland", "wales", "london", "manchester", "birmingham", "leeds", "bristol",
    "cambridge", "oxford", "edinburgh", "glasgow", "reading", "milton keynes", "nottingham", "leicester",
)  # fmt: skip
TITLE_BOOSTS = (
    ("head of", 25), ("lead", 20), ("principal", 18), ("staff", 15), ("senior", 12), ("forward deployed", 15),
    ("agentic", 15), ("architect", 10), ("solutions", 6), ("llm", 8), ("applied ai", 10), ("automation", 5),
)  # fmt: skip
TITLE_FALLBACK = re.compile(r"\b(ai|llm|gen ?ai|agent|ml)\b")
BOARD_SOURCES = ("greenhouse", "lever", "ashby")
UNKNOWN_LOCATION_OK_SOURCES = ("adzuna", "reed", "jooble", "greenhouse", "lever", "ashby")
UNKNOWN_LOCATION_FREE_SOURCES = ("adzuna", "reed", "jooble")
FULL_APPLY_TYPES = ("greenhouse", "lever", "ashby", "linkedin_easy_apply")
LOCAL_BONUS_MARKERS = ("birmingham", "wolverhampton", "west midlands", "solihull")
MONEY = re.compile(r"£\s?(\d[\d,.]*)\s*([kK])?|(\d[\d,.]*)\s*([kK])\s*GBP|(\d[\d,.]*)\s*GBP")
DAY_RATE_DAYS = 220
SALARY_SCALE_BASE = 60000
SALARY_SCALE_STEP = 4000
SALARY_SCALE_CAP = 25
PLAUSIBLE_ANNUAL = (15000, 1_000_000)


def money(text: str | None) -> tuple[float | None, float | None]:
    """Annual GBP range from free text: '£60,000 - £75,000', '£65k', '100k GBP', '£400/day' (x220)."""
    source = text or ""
    values: list[float] = []
    for match in MONEY.finditer(source):
        number = match.group(1) or match.group(3) or match.group(5)
        suffix = match.group(2) or match.group(4)
        try:
            value = float(number.replace(",", ""))
        except ValueError:
            continue
        if suffix:
            value *= 1000
        if "/day" in source or "daily" in source.lower():
            value *= DAY_RATE_DAYS
        if PLAUSIBLE_ANNUAL[0] < value < PLAUSIBLE_ANNUAL[1]:
            values.append(value)
    return (min(values), max(values)) if values else (None, None)


def assess(posting: Posting) -> Assessment:
    search = config.SEARCH
    title = posting.title.lower()
    location = (posting.location or "").lower()
    keywords = [k.lower() for k in search["keywords"]]
    if not (any(k in title for k in keywords) or TITLE_FALLBACK.search(title)):
        return Assessment(None, "title")
    if any(word in title for word in search["exclude_title_words"]):
        return Assessment(None, "excluded title")

    remote = "remote" in location
    hybrid = "hybrid" in location
    local = any(x in location for x in search["ok_locations"])
    uk = any(x in location for x in UK_MARKERS)
    if posting.source in BOARD_SOURCES and not (uk or (remote and any(x in location for x in ("emea", "europe", "uk")))):
        return Assessment(None, "not UK")

    # Happy to travel within reason, not relocating: remote, local, or UK hybrid only.
    needs_location_check = False
    if not (remote or local or (search.get("allow_uk_hybrid") and hybrid and uk)):
        # City-only adverts from aggregators: keep UK ones so screening can read the full advert.
        if not (posting.source in UNKNOWN_LOCATION_OK_SOURCES and (uk or posting.source in UNKNOWN_LOCATION_FREE_SOURCES)):
            return Assessment(None, "location")
        needs_location_check = True

    if posting.salary_min:
        lo, hi = posting.salary_min, posting.salary_max
    else:
        lo, hi = money(posting.salary_text or posting.description[:600])
    if hi and hi < search["min_salary_gbp"]:
        return Assessment(None, "salary")

    score = 50.0
    for marker, points in TITLE_BOOSTS:
        if marker in title:
            score += points
    if remote:
        score += 10
    if hybrid and not local and not remote:
        score -= 8  # travel needed
    if needs_location_check:
        score -= 10  # working pattern unknown until screening reads the advert
    if any(x in location for x in LOCAL_BONUS_MARKERS):
        score += 12
    if hi:
        score += min(SALARY_SCALE_CAP, (hi - SALARY_SCALE_BASE) / SALARY_SCALE_STEP)
    if posting.apply_type in FULL_APPLY_TYPES:
        score += 5
    return Assessment(round(score), "ok", lo, hi, needs_location_check)


def may_rescore(job: StoredJob) -> bool:
    """A stored job's score may be refreshed only while it is unscreened and not applied to."""
    return not is_applied(job.status) and not job.screened


def role_key(title: str, company: str) -> tuple[str, str]:
    return (re.sub(r"\W+", " ", title.lower()).strip(), company.lower().strip())


def dedupe_roles(
    scored: list[tuple[int, Posting, Assessment]],
) -> list[tuple[int, Posting, Assessment]]:
    """The same role seen on several sources: keep the best score, then sort best first."""
    best: dict[tuple[str, str], tuple[int, Posting, Assessment]] = {}
    for entry in scored:
        score, posting, _ = entry
        key = role_key(posting.title, posting.company)
        if key not in best or score > best[key][0]:
            best[key] = entry
    return sorted(best.values(), key=lambda entry: -entry[0])
