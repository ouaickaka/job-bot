"""Manager: read-side use cases for the MCP client (and any other reader). Never writes to the store.

Output is filtered, bounded and scrubbed here; engines hold the policy. Adverts and email subjects are third-party text:
they are returned only in fields named *_text or subject, and the server tells the host they are untrusted data.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobbot.contracts import JobBotError, Reply
from jobbot.engines import disclosure_engine, filtering_engine, matching_engine, screening_engine, search_engine, selection_engine
from jobbot.resource_access import document_access, job_store, report_access
from jobbot.utilities import config

log = logging.getLogger(__name__)
REPORT_NAMES = ("shortlist", "screened", "ats", "today", "learning", "replies")
APPLICATION_STATUSES = ("planned", "applied", "success", "failure")
INSIGHT_TOPICS = ("salary_evidence", "gaps", "learning", "pipeline")
RESPONSE_FORMATS = ("concise", "detailed")
CONCISE_ADVERT_CHARS = 600
DETAILED_ADVERT_CHARS = 6000
REPLY_WINDOW_DAYS = 14
ACTION_REPLY_LIMIT = 10
INSIGHT_LIMIT_DEFAULT = 10
INSIGHT_LIMIT_MAX = 50


def _store(store: job_store.JobStore | None) -> job_store.JobStore:
    return store if store is not None else job_store.JobStore()


def job_id_of(job) -> str:
    return f"{job.source}:{job.ext_id}"


def key_from_id(text: str) -> tuple[str, str]:
    """Split a job_id ('source:ext_id'). Validation only checks the shape; existence is checked against the store."""
    if not isinstance(text, str) or ":" not in text:
        raise JobBotError(f"job_id must look like 'reed:1234567', got {text!r}; use jobs_search to find valid ids")
    source, ext_id = text.split(":", 1)
    if not source or not ext_id.strip():
        raise JobBotError(f"job_id must look like 'reed:1234567', got {text!r}; use jobs_search to find valid ids")
    return source, ext_id


def _data_relative(path: str | None) -> str | None:
    """Paths leave the server only relative to data/; anything else is reduced to its file name."""
    if not path:
        return None
    candidate = Path(path)
    try:
        return candidate.relative_to(config.DATA_DIR).as_posix()
    except ValueError:
        return candidate.name


def _pools(db: job_store.JobStore) -> dict[tuple[str, str], str]:
    exploit, explore = selection_engine.eligible(db.load_all_jobs(), db.application_keys())
    pools = {job.key: selection_engine.POOL_POT_LUCK for job in explore}
    pools.update({job.key: selection_engine.POOL_BEST for job in exploit})
    return pools


def _summary(job, pool: str | None) -> dict[str, Any]:
    return {
        "job_id": job_id_of(job),
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "work": search_engine.classify_work(job.location),
        "score": search_engine.score_of(job),
        "ats_tailored": job.ats_score_tailored,
        "pool": pool,
        "source": job.source,
        "url": job.url,
    }


def search(
    query: str | None = None,
    pool: str | None = None,
    min_score: int | None = None,
    work: str | None = None,
    source: str | None = None,
    since: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    *,
    store: job_store.JobStore | None = None,
) -> dict[str, Any]:
    if pool is not None and pool not in (selection_engine.POOL_BEST, selection_engine.POOL_POT_LUCK):
        raise JobBotError("pool must be 'best_match' or 'pot_luck' (or omitted)")
    if work is not None and work not in search_engine.WORK_PATTERNS:
        raise JobBotError(f"work must be one of {', '.join(search_engine.WORK_PATTERNS)} (or omitted)")
    if min_score is not None and not isinstance(min_score, int):
        raise JobBotError("min_score must be a whole number, for example 80")
    since_iso = search_engine.parse_date(since, "since") if since else None
    db = _store(store)
    pools = _pools(db)
    matches = search_engine.filter_jobs(
        db.shortlist(),
        pools=pools,
        query=query,
        pool=pool,
        min_score=min_score,
        work=work,
        source=source,
        since=since_iso,
    )
    items, next_cursor = search_engine.page(matches, cursor, limit)
    return {
        "jobs": [_summary(job, pools.get(job.key)) for job in items],
        "total_matching": len(matches),
        "next_cursor": next_cursor,
    }


def get(job_id: str, response_format: str = "concise", *, store: job_store.JobStore | None = None) -> dict[str, Any]:
    if response_format not in RESPONSE_FORMATS:
        raise JobBotError("response_format must be 'concise' or 'detailed'")
    key = key_from_id(job_id)
    db = _store(store)
    job = db.find_job(key)
    if job is None:
        raise JobBotError(f"no job with id {job_id!r}; use jobs_search to find valid ids")
    detailed = response_format == "detailed"
    limit = DETAILED_ADVERT_CHARS if detailed else CONCISE_ADVERT_CHARS
    advert, truncated = disclosure_engine.clean_text(screening_engine.with_spec(job.description, job.spec_text), limit)
    result: dict[str, Any] = {
        **_summary(job, _pools(db).get(job.key)),
        "status": job.status,
        "apply_type": job.apply_type,
        "response_format": response_format,
        "advert_text": advert,
        "advert_truncated": truncated,
        "untrusted_fields": ["advert_text"],
        "hint": None,
    }
    if truncated and not detailed:
        result["hint"] = "advert_text is truncated; call jobs_get with response_format='detailed' for up to 6000 characters"
    if detailed:
        result.update(
            {
                "screening": {
                    "location_ok": job.jev_location,
                    "seniority": job.jev_seniority,
                    "fit": job.jev_fit,
                    "red_flag": job.jev_redflag,
                    "final_score": job.final_score,
                },
                "match": {
                    "base_score": job.ats_score,
                    "tailored_score": job.ats_score_tailored,
                    "added_terms": job.ats_missing_true,
                    "gaps": job.ats_gaps,
                },
                "cv_pdf": _data_relative(job.tailored_cv),
                "sources": [{"source": job.source, "url": job.url}],
                "first_seen": (job.first_seen or "")[:10] or None,
                "spec_attached": bool(job.spec_text),
            }
        )
    return result


def reply_view(reply: Reply) -> dict[str, Any]:
    """A reply without its body (bodies are not stored). reply_id is a stable hash of the message id."""
    return {
        "reply_id": hashlib.sha1(reply.msg_id.encode()).hexdigest()[:12],
        "received": reply.received[:10],
        "kind": reply.kind,
        "needs_reply": (reply.needs_reply or 0) > 0.6,
        "company": reply.company,
        "role": reply.role,
        "salary": reply.salary,
        "interview_when": reply.interview_when,
        "attachments": [_data_relative(p) for p in reply.attachments],
        "subject": reply.subject,
        "untrusted_fields": ["subject"],
    }


def today(day: str | None = None, *, store: job_store.JobStore | None = None) -> dict[str, Any]:
    db = _store(store)
    day = search_engine.parse_date(day, "date") if day else date.today().isoformat()
    cutoff = (date.fromisoformat(day) - timedelta(days=REPLY_WINDOW_DAYS)).isoformat()
    picks = [
        {
            "job_id": job_id_of(p.job),
            "title": p.job.title,
            "company": p.job.company,
            "pool": p.pool,
            "arm": p.arm,
            "draw": round(p.theta, 3),
            "ats_tailored": p.job.ats_score_tailored,
            "url": p.job.url,
        }
        for p in db.planned_picks(day)
    ]
    waiting = [reply_view(r) for r in db.load_replies(newest_first=True) if (r.needs_reply or 0) > 0.6 and r.received[:10] >= cutoff][
        :ACTION_REPLY_LIMIT
    ]
    return {"date": day, "picks": picks, "replies_needing_action": waiting}


def applications(
    status: str | None = None,
    since: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    *,
    store: job_store.JobStore | None = None,
) -> dict[str, Any]:
    if status is not None and status not in APPLICATION_STATUSES:
        raise JobBotError(f"status must be one of {', '.join(APPLICATION_STATUSES)} (or omitted)")
    since_iso = search_engine.parse_date(since, "since") if since else None
    rows = []
    for view in _store(store).applications_view():
        state = view.outcome or ("applied" if view.applied_on else "planned")
        if status is not None and state != status:
            continue
        if since_iso and (view.applied_on or view.planned_on or "")[:10] < since_iso:
            continue
        rows.append(
            {
                "job_id": job_id_of(view.job),
                "title": view.job.title,
                "company": view.job.company,
                "status": state,
                "pool": view.pool,
                "planned_on": view.planned_on,
                "applied_on": view.applied_on,
                "outcome": view.outcome,
                "outcome_on": view.outcome_on,
            }
        )
    items, next_cursor = search_engine.page(rows, cursor, limit)
    return {"applications": items, "total_matching": len(rows), "next_cursor": next_cursor}


def insight(topic: str, limit: int | None = None, *, store: job_store.JobStore | None = None) -> dict[str, Any]:
    if topic not in INSIGHT_TOPICS:
        raise JobBotError(f"topic must be one of {', '.join(INSIGHT_TOPICS)}")
    size = INSIGHT_LIMIT_DEFAULT if limit is None else limit
    if not isinstance(size, int) or not 1 <= size <= INSIGHT_LIMIT_MAX:
        raise JobBotError(f"limit must be from 1 to {INSIGHT_LIMIT_MAX}")
    db = _store(store)
    if topic == "salary_evidence":
        return _salary_evidence(db, size)
    if topic == "gaps":
        return _gaps(db, size)
    if topic == "learning":
        return _learning(db, size)
    return _pipeline(db)


def _salary_evidence(db: job_store.JobStore, size: int) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for job in db.load_all_jobs():
        if job.salary_text or job.salary_lo is not None:
            low, high = (job.salary_lo, job.salary_hi) if job.salary_lo is not None else filtering_engine.money(job.salary_text)
            rows.append(
                {
                    "source": "advert",
                    "ref": job_id_of(job),
                    "when": (job.first_seen or "")[:10],
                    "text": disclosure_engine.redact(job.salary_text)[:120],
                    "low_gbp": low,
                    "high_gbp": high,
                }
            )
    for reply in db.load_replies(newest_first=True):
        if reply.salary:
            low, high = filtering_engine.money(reply.salary)
            rows.append(
                {
                    "source": "reply",
                    "ref": reply_view(reply)["reply_id"],
                    "when": reply.received[:10],
                    "text": disclosure_engine.redact(reply.salary)[:120],
                    "low_gbp": low,
                    "high_gbp": high,
                }
            )
    rows.sort(key=lambda row: row["when"], reverse=True)
    lows = [row["low_gbp"] for row in rows if row["low_gbp"] is not None]
    highs = [row["high_gbp"] for row in rows if row["high_gbp"] is not None]
    return {
        "topic": "salary_evidence",
        "items": rows[:size],
        "summary": {"figures": len(rows), "lowest_gbp": min(lows) if lows else None, "highest_gbp": max(highs) if highs else None},
        "truncated": len(rows) > size,
    }


def _gaps(db: job_store.JobStore, size: int) -> dict[str, Any]:
    aggregated = matching_engine.aggregate_gaps(db.matched_shortlist())
    items = [
        {"term": term, "jobs_wanting_it": count, "example_job_ids": [f"{s}:{e}" for s, e in keys[:3]]}
        for term, count, keys in aggregated[:size]
    ]
    return {
        "topic": "gaps",
        "items": items,
        "summary": {"note": "These skills are wanted by adverts but are NOT claimed on the CV. Never claim them."},
        "truncated": len(aggregated) > size,
    }


def _learning(db: job_store.JobStore, size: int) -> dict[str, Any]:
    exploit, explore = selection_engine.eligible(db.load_all_jobs(), db.application_keys())
    stats = selection_engine.arm_stats(db.outcomes_by_arm())
    arms = {selection_engine.arm_of(job) for job in (*exploit, *explore)}
    rows = selection_engine.learning_rows(stats, arms)
    items = [
        {"arm": row.arm, "applied": row.applied, "positive_replies": row.positive, "reply_rate": f"{row.posterior:.1%}"}
        for row in rows[:size]
    ]
    return {"topic": "learning", "items": items, "summary": {"arms": len(rows), "prior_reply_rate": "5%"}, "truncated": len(rows) > size}


def _pipeline(db: job_store.JobStore) -> dict[str, Any]:
    return {
        "topic": "pipeline",
        "items": [],
        "summary": {
            "counts": db.counts(),
            "last_run": report_access.read_run_status(),
            "layers": {
                "raw": "not built yet (planned phase 2)",
                "silver": "jobs and replies tables",
                "gold": "shortlist, ATS matches, applications",
            },
        },
        "truncated": False,
    }


def tailored_summary(
    job_key: tuple[str, str], markdown: str, base_score: int | None, tailored_score: int | None, added: list[str], pdf: str | None
) -> dict[str, Any]:
    """The jobs_tailor_cv result. The CV is returned as-is: it is the owner's own document, so it is not scrubbed."""
    return {
        "job_id": f"{job_key[0]}:{job_key[1]}",
        "cv_markdown": markdown,
        "added_terms": added,
        "ats_before": base_score,
        "ats_after": tailored_score,
        "cv_pdf": _data_relative(pdf),
    }


def report_markdown(name: str) -> str:
    if name not in REPORT_NAMES:
        raise JobBotError(f"unknown report {name!r}; valid names: {', '.join(REPORT_NAMES)}")
    text = report_access.read_report(name)
    if text is None:
        raise JobBotError("this report has not been generated yet; run jobs_run(task='search') or jobs_run(task='tracking')")
    return disclosure_engine.redact(text)


def base_cv_markdown() -> str:
    """The base CV, as the owner's own document (returned unscrubbed on purpose)."""
    return document_access.read_base_cv()


def tailored_cv_markdown(job_id: str, *, store: job_store.JobStore | None = None) -> str:
    key = key_from_id(job_id)
    job = _store(store).find_job(key)
    if job is None or not job.tailored_cv:
        raise JobBotError("no tailored CV exists for this job; call jobs_tailor_cv with its job_id first")
    markdown = Path(job.tailored_cv).with_suffix(".md").resolve()
    if not markdown.is_relative_to(config.DATA_DIR.resolve()):
        raise JobBotError("refused: the CV path is outside data/")
    if not markdown.exists():
        raise JobBotError("the tailored CV file is missing on disk; call jobs_tailor_cv again to regenerate it")
    return markdown.read_text()


def search_engine_date(value: str) -> str:
    """Validated YYYY-MM-DD for write tools (shared rule with the read tools)."""
    return search_engine.parse_date(value, "value")
