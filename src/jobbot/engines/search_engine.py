"""Engine: filtering, ordering, paging and input rules for search and application lists. Pure: no I/O."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from datetime import date

from jobbot.contracts import JobBotError, StoredJob

PAGE_DEFAULT = 10
PAGE_MAX = 50
WORK_PATTERNS = ("remote", "hybrid", "unspecified")


def classify_work(location: str | None) -> str:
    """Only what the advert says: 'remote', 'hybrid', or 'unspecified' (never guessed as onsite)."""
    text = (location or "").lower()
    if "remote" in text:
        return "remote"
    if "hybrid" in text:
        return "hybrid"
    return "unspecified"


def score_of(job: StoredJob) -> int:
    return int(job.final_score if job.final_score is not None else (job.score or 0))


def filter_jobs(
    jobs: Sequence[StoredJob],
    *,
    pools: dict[tuple[str, str], str],
    query: str | None = None,
    pool: str | None = None,
    min_score: int | None = None,
    work: str | None = None,
    source: str | None = None,
    since: str | None = None,
) -> list[StoredJob]:
    needle = (query or "").strip().lower()
    kept = []
    for job in jobs:
        if needle and needle not in f"{job.title} {job.company} {job.location}".lower():
            continue
        if pool and pools.get(job.key) != pool:
            continue
        if min_score is not None and score_of(job) < min_score:
            continue
        if work and classify_work(job.location) != work:
            continue
        if source and job.source != source:
            continue
        if since and (job.first_seen or "")[:10] < since:
            continue
        kept.append(job)
    return sorted(kept, key=lambda job: -score_of(job))


def parse_date(value: str, field: str = "date") -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as exc:
        raise JobBotError(f"{field} must be a date like 2026-05-01, got {value!r}") from exc


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"offset:{offset}".encode()).decode()


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        text = base64.urlsafe_b64decode(cursor.encode()).decode()
        kind, _, number = text.partition(":")
        if kind == "offset" and number.isdigit():
            return int(number)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        pass
    raise JobBotError("cursor is not valid: pass next_cursor from the previous page back unchanged, or omit it")


def page[T](items: Sequence[T], cursor: str | None, limit: int | None) -> tuple[list[T], str | None]:
    size = PAGE_DEFAULT if limit is None else limit
    if not isinstance(size, int) or not 1 <= size <= PAGE_MAX:
        raise JobBotError(f"limit must be a whole number from 1 to {PAGE_MAX} (default {PAGE_DEFAULT}), got {limit!r}")
    start = decode_cursor(cursor)
    end = start + size
    return list(items[start:end]), (encode_cursor(end) if end < len(items) else None)
