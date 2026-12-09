"""Engine: Thompson sampling for the daily applications (explore / exploit). Pure: no I/O.

Arms are role family x seniority x channel. Each arm keeps Beta(1 + positive, PRIOR_B + failures) over "got a positive
reply". Every candidate gets one draw from its arm's Beta; the highest draws fill the day. Hard rules are never explored.
Thompson sampling: Agrawal & Goyal 2012; Kaufmann, Korda & Munos 2012.
"""

from __future__ import annotations

import random
from collections.abc import Iterable

from jobbot.contracts import ArmRow, Pick, StoredJob, is_applied
from jobbot.engines.filtering_engine import role_key
from jobbot.utilities import config

DAILY_TOTAL = config.APPLY["daily_total"]
LINKEDIN_CAP = config.APPLY["linkedin_daily"]
PRIOR_B = 19  # Beta(1, 19): prior mean 5% positive-reply rate for cold applications
JEV_LOCATION_FLOOR = 0.35
RED_FLAG_CEILING = 0.7
EXPLOIT_MIN_ATS = 70
EXPLOIT_BOOST = 0.002
POOL_BEST = "best_match"
POOL_POT_LUCK = "pot_luck"
FAMILIES = (
    ("forward deployed", "forward_deployed"), ("head of", "head_of"), ("director", "head_of"), ("vp", "head_of"),
    ("architect", "architect"), ("solutions", "solutions"), ("manager", "manager"), ("automation", "automation"),
    ("strateg", "strategy"), ("consult", "consulting"), ("lead", "lead_engineer"), ("staff", "lead_engineer"),
    ("principal", "lead_engineer"), ("engineer", "engineer"), ("developer", "engineer"),
)  # fmt: skip
COMPANY_ATS_TYPES = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters")

ArmStats = dict[str, tuple[int, int]]


def family(title: str | None) -> str:
    text = (title or "").lower()
    return next((name for marker, name in FAMILIES if marker in text), "other")


def channel(apply_type: str | None) -> str:
    if apply_type == "linkedin_easy_apply":
        return "linkedin"
    return "company_ats" if apply_type in COMPANY_ATS_TYPES else "board"


def arm_of(job: StoredJob) -> str:
    return f"{family(job.title)}|{job.jev_seniority or 'unknown'}|{channel(job.apply_type)}"


def passes_hard_rules(job: StoredJob) -> bool:
    """UK location, no red flag, not junior. Unscreened jobs (no Jev location) never pass."""
    return (
        job.jev_location is not None
        and job.jev_location >= JEV_LOCATION_FLOOR
        and (job.jev_redflag or 0) <= RED_FLAG_CEILING
        and (job.jev_seniority or "") != "junior"
    )


def eligible(jobs: Iterable[StoredJob], applied_keys: set[tuple[str, str]]) -> tuple[list[StoredJob], list[StoredJob]]:
    """(best-match pool, pot-luck pool). Jobs already applied to, or with an applied status, are never candidates."""
    exploit: list[StoredJob] = []
    explore: list[StoredJob] = []
    for job in jobs:
        if job.key in applied_keys or is_applied(job.status) or not passes_hard_rules(job):
            continue
        if job.status == "shortlist" and (job.ats_score_tailored or 0) >= EXPLOIT_MIN_ATS:
            exploit.append(job)
        elif _is_pot_luck(job):
            explore.append(job)
    return exploit, explore


def _is_pot_luck(job: StoredJob) -> bool:
    if not job.screened:
        return False
    if job.status == "filtered:jev_poor_fit" and job.jev_fit is not None and job.jev_fit >= 0.5:
        return True
    if job.status == "shortlist" and 40 <= (job.ats_score_tailored or 0) <= 69:
        return True
    return job.status == "shortlist" and not job.ats_done


def arm_stats(outcomes: Iterable[tuple[str, str]]) -> ArmStats:
    stats: ArmStats = {}
    for arm, outcome in outcomes:
        positive, negative = stats.get(arm, (0, 0))
        stats[arm] = (positive + (outcome == "success"), negative + (outcome == "failure"))
    return stats


def draw(exploit: list[StoredJob], explore: list[StoredJob], stats: ArmStats, today: str) -> list[Pick]:
    """Today's picks. Deterministic for a given date, so a re-run gives the same day."""
    rnd = random.Random(today)
    scored: list[tuple[float, StoredJob, str, str]] = []
    for pool, jobs in ((POOL_BEST, exploit), (POOL_POT_LUCK, explore)):
        for job in jobs:
            arm = arm_of(job)
            positive, negative = stats.get(arm, (0, 0))
            theta = rnd.betavariate(1 + positive, PRIOR_B + negative)
            if pool == POOL_BEST:
                theta *= 1.0 + EXPLOIT_BOOST * (job.final_score or 0)
            scored.append((theta, job, pool, arm))
    scored.sort(key=lambda entry: -entry[0])

    picks: list[Pick] = []
    seen: set[tuple[str, str]] = set()
    linkedin = 0
    for theta, job, pool, arm in scored:
        key = role_key(job.title, job.company)
        if key in seen:
            continue
        is_linkedin = channel(job.apply_type) == "linkedin"
        if is_linkedin and linkedin >= LINKEDIN_CAP:
            continue
        seen.add(key)
        picks.append(Pick(theta=theta, job=job, pool=pool, arm=arm))
        linkedin += int(is_linkedin)
        if len(picks) >= DAILY_TOTAL:
            break
    return picks


def learning_rows(stats: ArmStats, arms: set[str]) -> list[ArmRow]:
    """Every arm with a candidate or an outcome, best posterior first."""
    rows = []
    for arm in sorted(arms | set(stats)):
        positive, negative = stats.get(arm, (0, 0))
        applied = positive + negative
        rows.append(ArmRow(arm, applied, positive, (1 + positive) / (1 + PRIOR_B + applied)))
    return sorted(rows, key=lambda row: -((row.positive + 1) / (row.applied + 1 + PRIOR_B)))
