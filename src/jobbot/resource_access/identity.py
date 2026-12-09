"""ResourceAccess (silver): what makes two source postings the same job. Pure, stdlib only.

A job is identified by its dedup key: normalised title | normalised company | location bucket. Postings with the same
key are one job. A posting whose title is a near-copy (difflib ratio >= 0.9) of a job's title, from the same company and
the same location bucket, joins that job too. Different seniority ("Lead AI Engineer" vs "AI Engineer") stays apart.

The canonical job_id is sha1 of the dedup key of the FIRST posting that created the job. It never changes after that, so
(source, ext_id) links keep pointing at the same job across runs and rebuilds.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any

FUZZY_TITLE_RATIO = 0.9
LEGAL_WORDS = frozenset({"ltd", "limited", "plc", "llc", "inc", "incorporated", "group", "uk", "the", "co", "company", "holdings"})
NOISE_PHRASES = re.compile(r"\b(fully remote|remote|hybrid|on ?site|uk|full ?time|permanent)\b")
BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")
UK_HINTS = (
    "uk", "united kingdom", "england", "scotland", "wales", "remote", "london", "wolverhampton", "birmingham",
    "west midlands", "solihull", "coventry", "walsall", "dudley", "telford", "stafford", "lichfield", "manchester",
    "leeds", "bristol", "cambridge", "oxford", "edinburgh", "glasgow", "reading", "nottingham", "leicester",
)  # fmt: skip


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and ")).split())


def norm_title(title: str) -> str:
    """'AI Engineer (Remote)' and 'AI Engineer - remote, UK' both become 'ai engineer'."""
    text = BRACKETED.sub(" ", title.lower())
    return _words(NOISE_PHRASES.sub(" ", text))


def norm_company(company: str) -> str:
    return " ".join(word for word in _words(company).split() if word not in LEGAL_WORDS)


def location_bucket(location: str | None) -> str:
    """'uk' for anything in the UK or remote (every source is a UK search), otherwise 'other:<place>'."""
    text = (location or "").lower()
    if not text.strip() or any(hint in text for hint in UK_HINTS):
        return "uk"
    return "other:" + _words(text)[:60]


def dedup_key(title: str, company: str, location: str | None) -> tuple[str, str, str, str]:
    """(key, normalised title, normalised company, bucket). The key is what the canonical job_id is hashed from."""
    nt, nc, bucket = norm_title(title), norm_company(company), location_bucket(location)
    return f"{nt}|{nc}|{bucket}", nt, nc, bucket


def job_id_for(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()


def titles_match(first: str, second: str) -> bool:
    """Fuzzy title match on normalised titles (same company and bucket are checked by the caller)."""
    return difflib.SequenceMatcher(None, first, second).ratio() >= FUZZY_TITLE_RATIO


def choose_primary(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """The posting that represents its job. Keys: source, ext_id, filter_status, score, first_seen, gold (screened or applied).

    Order: a posting with Jev or application results first (so gold stays visible), then a shortlisted one, then the
    higher filter score, then the earliest sighting, then source and ext_id for a stable tie-break.
    """

    def rank(row: dict[str, Any]) -> tuple:
        return (
            not row["gold"],
            row["filter_status"] != "shortlist",
            -(row["score"] or 0),
            row["first_seen"] or "",
            row["source"],
            row["ext_id"],
        )

    return min(candidates, key=rank)
