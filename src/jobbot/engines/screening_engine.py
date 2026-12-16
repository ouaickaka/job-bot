"""Engine: the Jev screening policy. Builds the questions and the state, and turns answers into a score and a status."""

from __future__ import annotations

from jobbot.contracts import Screening, StoredJob
from jobbot.engines.filtering_engine import role_key
from jobbot.utilities import config

STATE_ADVERT_LIMIT = 5000
SENIORITY_ADJUST = {"junior": -60, "mid": -10, "senior": 5, "leadership": 10}
LOCATION_FLOOR = 0.35
RED_FLAG_CEILING = 0.7
FIT_FLOOR = 0.9

QUESTIONS: dict = {
    "location_ok": {
        "type": "noul",
        "instructions": (
            "Can Kaka do this job from Wolverhampton (West Midlands, UK) without relocating, given he is happy to commute "
            "or travel within reason for hybrid work, including to London (about 1h15 by train)?"
        ),
        "criteria": {
            "true": (
                "Fully remote in the UK, hybrid with occasional travel, based within commuting distance of the West Midlands, "
                "or London-based with up to three office days a week"
            ),
            "false": "Requires relocation, full-time on-site presence far from the Midlands (London five days a week counts), or is outside the UK",
        },
    },
    "seniority": {
        "type": "choice",
        "instructions": "What seniority level is this role?",
        "criteria": {
            "junior": "Junior, graduate or entry level",
            "mid": "Mid-level engineer",
            "senior": "Senior or lead individual contributor",
            "leadership": "Head of, director, principal or manager of a team",
        },
    },
    "fit": {
        "type": "score",
        "instructions": "How well does Kaka's experience match what this role actually requires?",
        "criteria": [
            "Poor fit: core requirements he lacks (e.g. ML research, a stack he hasn't used)",
            "Partial fit: some overlap but notable gaps",
            "Good fit: most requirements match his experience",
            "Strong fit: closely matches his production AI, agentic and leadership experience",
        ],
    },
    "red_flag": {
        "type": "noul",
        "instructions": "Does the advert contain a hard requirement Kaka clearly cannot meet (security clearance, a specific degree, visa-only, mandatory 5 days on-site far away, or a language other than English)?",
        "criteria": {"true": "Has a disqualifying hard requirement", "false": "No disqualifying hard requirement"},
    },
}


def with_spec(description: str, spec_text: str) -> str:
    """The advert, plus any job specification a recruiter sent, as one text for screening and matching."""
    if not spec_text:
        return description
    return f"{description}\n\nJob specification:\n{spec_text}"


SPEC_HEADER = "\n\nJob specification:\n"
SPEC_SHARE = 3  # at most a third of the state budget goes to a recruiter's spec, so it is never cut off


def build_state(job: StoredJob, advert_text: str) -> dict:
    if job.spec_text:
        spec = job.spec_text[: STATE_ADVERT_LIMIT // SPEC_SHARE]
        advert = advert_text[: STATE_ADVERT_LIMIT - len(spec) - len(SPEC_HEADER)] + SPEC_HEADER + spec
    else:
        advert = advert_text[:STATE_ADVERT_LIMIT]
    return {
        "candidate": config.PROFILE,
        "job_title": job.title,
        "company": job.company,
        "location": job.location or "",
        "salary": job.salary_text or "",
        "advert": advert,
    }


def combine(score: int | None, answers: dict) -> Screening:
    """Final score and status from the Jev answers. The formula and the thresholds are policy."""
    location_ok = answers["location_ok"]["noul"]
    red_flag = answers["red_flag"]["noul"]
    seniority = answers["seniority"]["choice"]
    fit = answers["fit"]["score"]
    final = score + (fit - 1.5) * 20 + (location_ok - 0.5) * 30 - red_flag * 40 + SENIORITY_ADJUST[seniority]
    if location_ok < LOCATION_FLOOR:
        status = "filtered:jev_location"
    elif red_flag > RED_FLAG_CEILING:
        status = "filtered:jev_redflag"
    elif seniority == "junior":
        status = "filtered:jev_junior"
    elif fit < FIT_FLOOR:
        status = "filtered:jev_poor_fit"
    else:
        status = "shortlist"
    return Screening(
        location_ok=location_ok,
        seniority=seniority,
        fit=fit,
        red_flag=red_flag,
        final_score=round(final),
        status=status,
    )


def dedupe_screened(rows: list[StoredJob]) -> list[StoredJob]:
    """First row per role (rows arrive best-first). Used for the screened report only."""
    seen: set[tuple[str, str]] = set()
    unique: list[StoredJob] = []
    for row in rows:
        key = role_key(row.title, row.company)
        if key not in seen:
            seen.add(key)
            unique.append(row)
    return unique
