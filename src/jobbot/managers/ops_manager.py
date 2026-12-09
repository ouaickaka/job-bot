"""Manager: operations on the data itself. Run status, the silver replay from bronze, legacy migration and retention.

Each use case here is a complete job on its own. Sequencing across use cases (the rebuild order, offline policy) lives in
clients/steps.py. Nothing here calls another manager.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobbot.contracts import Assessment, JobBotError, Match, Posting, Reply, Screening, StoredAttachment
from jobbot.engines import disclosure_engine, filtering_engine, reply_engine
from jobbot.resource_access import advert_access, job_store, postings_access, raw_store, report_access
from jobbot.utilities import config

log = logging.getLogger(__name__)
SHORTLIST = "shortlist"
PROBLEM_FILE = "problems.jsonl"
PROBLEM_SUMMARY_CHARS = 200
PROBLEM_DETAILS_CHARS = 2000


def record_run(report: dict[str, Any]) -> None:
    """Keep the last run's timings and failures for pipeline_status (data/last_run.json)."""
    report_access.write_run_status(report)


def record_problem(summary: str, details: str | None = None) -> dict[str, Any]:
    """Append one harness or environment problem to data/problems.jsonl. Logs only: nothing is sent anywhere.

    Contact details are redacted before writing, and the sizes are capped, so a stray paste cannot fill the file.
    """
    text = (summary or "").strip()
    if not text:
        raise JobBotError("summary is empty; say what went wrong in one sentence, for example 'reed returned 429 twice'")
    entry = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": disclosure_engine.redact(text)[:PROBLEM_SUMMARY_CHARS],
        "details": disclosure_engine.redact((details or "").strip())[:PROBLEM_DETAILS_CHARS],
    }
    path = config.DATA_DIR / PROBLEM_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"recorded": True, "file": PROBLEM_FILE, "at": entry["at"]}


def _store(store: job_store.JobStore | None) -> job_store.JobStore:
    return store if store is not None else job_store.JobStore()


def replay_silver(*, store: job_store.JobStore | None = None) -> dict[str, int]:
    """Rebuild silver postings and adverts from bronze, in replay order. Upsert only: nothing in silver is deleted.

    The same engine and the same adapter parsers as a live run are used, so the result matches what discover and screen
    produced when they recorded these payloads. Job mail is replayed by tracking_manager.replay_replies.
    """
    db = _store(store)
    postings = 0
    adverts = 0
    with db.transaction():
        for record in raw_store.records("posting"):
            found = postings_access.parse_recorded(record.source, raw_store.read(record), record.query, record.status, record.fetched_at)
            for posting in found:
                assessment = filtering_engine.assess(posting)
                existing = db.find_job(posting.key)
                if existing is None:
                    db.insert_job(posting, assessment, record.fetched_at, origin="bronze")
                elif filtering_engine.may_rescore(existing):
                    db.update_assessment(posting.key, assessment.score, assessment.status)
                postings += 1
        for record in raw_store.records("advert"):
            key = (record.source, str(record.query.get("ext_id", "")))
            current = db.find_posting(key)
            if current is None:
                continue
            advert = advert_access.parse_recorded(record.source, raw_store.read(record), record.query, record.status, current.description)
            if advert.description and advert.description != current.description:
                db.set_description(key, advert.description)
            if advert.apply_type is not None:
                db.set_apply_link(key, advert.url, advert.apply_type)
            adverts += 1
    log.info("silver from bronze: %d postings, %d adverts replayed", postings, adverts)
    return {"postings": postings, "adverts": adverts}


# --- legacy migration -------------------------------------------------------------


def _legacy_filter_status(status: str, score: int | None) -> str:
    """The filter-gate status a legacy row had before any Jev screening (the screening's own status is kept separately)."""
    if status == SHORTLIST or status.startswith("applied") or status.startswith("filtered:jev"):
        return SHORTLIST if score else "filtered:unscored"
    return status


def _legacy_screening_status(status: str) -> str:
    if status == SHORTLIST or status.startswith("filtered:jev"):
        return status
    return SHORTLIST  # applied rows passed the screen; their applied state is held by the application row


def migrate_legacy(legacy_path: Path | None = None, *, warehouse: job_store.JobStore | None = None) -> dict[str, Any]:
    """Convert a pre-medallion data/jobs.db into the warehouse. The legacy file is opened read-only and never changed.

    Legacy rows have no bronze payloads, so they enter silver with origin 'legacy'. Idempotent: running it again changes
    nothing. Applications, outcomes, replies and every screening and match are carried over as they were.
    """
    legacy = Path(legacy_path) if legacy_path is not None else config.legacy_db_path()
    if not legacy.exists():
        raise JobBotError(f"no legacy database at {legacy}: nothing to migrate")
    data = job_store.read_legacy(legacy)
    db = warehouse if warehouse is not None else job_store.JobStore(config.warehouse_path())
    legacy_shortlisted = sum(1 for row in data.jobs if row["status"] == SHORTLIST)
    skipped_applications = 0
    with db.transaction():
        for row in data.jobs:
            key = (row["source"], row["ext_id"])
            filter_status = _legacy_filter_status(row["status"] or "", row["score"])
            reason = filter_status.split(":", 1)[1] if filter_status.startswith("filtered:") else "ok"
            score = row["score"] if filter_status == SHORTLIST else None
            posting = Posting(
                source=row["source"],
                ext_id=row["ext_id"],
                title=row["title"] or "",
                company=row["company"] or "",
                location=row["location"] or "",
                url=row["url"],
                apply_type=row["apply_type"] or "",
                description=row["description"] or "",
                posted=row["posted"],
                salary_min=row["salary_lo"],
                salary_max=row["salary_hi"],
                salary_text=row["salary_text"] or "",
            )
            assessment = Assessment(score, reason, row["salary_lo"], row["salary_hi"])
            db.insert_job(
                posting, assessment, datetime.fromisoformat(row["first_seen"]) if row["first_seen"] else datetime.now(UTC), "legacy"
            )
            if row["spec_text"]:
                db.set_job_spec(key, row["spec_text"])
            if row["screened_at"] is not None:
                db.save_screening(
                    key,
                    Screening(
                        location_ok=row["jev_location"],
                        seniority=row["jev_seniority"],
                        fit=row["jev_fit"],
                        red_flag=row["jev_redflag"],
                        final_score=round(row["final_score"]) if row["final_score"] is not None else None,
                        status=_legacy_screening_status(row["status"] or ""),
                    ),
                )
            if row["ats_at"] is not None:
                required_nice = _json(row["ats_required"]) or {}
                db.save_match(
                    key,
                    Match(
                        base_score=row["ats_score"],
                        tailored_score=row["ats_score_tailored"],
                        added_terms=_json(row["ats_missing_true"]) or [],
                        gaps=_json(row["ats_gaps"]) or [],
                        required=required_nice.get("required", []),
                        nice=required_nice.get("nice", []),
                        pdf_path=row["tailored_cv"],
                    ),
                )
        for row in data.applications:
            if not db.restore_application((row["source"], row["ext_id"]), row):
                skipped_applications += 1
        for row in data.replies:
            reply = _legacy_reply(row)
            attachments = [StoredAttachment(Path(p).name, "", "", p) for p in reply.attachments]
            db.save_reply(reply, attachments, origin="legacy")
        db.refresh_all()
    report = {
        "legacy": {
            "jobs": len(data.jobs),
            "shortlisted": legacy_shortlisted,
            "applications": len(data.applications),
            "replies": len(data.replies),
        },
        "warehouse": db.counts(),
        "applications_without_a_posting": skipped_applications,
    }
    log.info("migrated %s: %s", legacy.name, report)
    return report


def _json(text: str | None) -> Any:
    return json.loads(text) if text else None


def _legacy_reply(row: dict[str, Any]) -> Reply:
    return Reply(
        msg_id=row["msg_id"],
        received=row["received"] or "",
        sender=row["sender"] or "",
        subject=row["subject"] or "",
        kind=row["kind"] or "",
        confidence=row["confidence"],
        needs_reply=row["needs_reply"],
        company=row["company"],
        role=row["role"],
        salary=row["salary"],
        interview_when=row["interview_when"],
        bonus=row["bonus"],
        notice_period=row["notice_period"],
        start_date=row["start_date"],
        attachments=_json(row["attachments"]) or [],
        spec_text=row["spec_text"],
    )


# --- retention ----------------------------------------------------------------------


def prune_bronze(days: int | None = None, *, now: datetime | None = None, store: job_store.JobStore | None = None) -> dict[str, Any]:
    """Delete bronze payloads fetched more than `days` days ago. Emails and attachments linked to applications are kept.

    Silver and gold are never pruned. A pruned decision or advert can no longer be replayed, so a later rebuild keeps the
    stored results for those jobs (rebuild never deletes what it cannot reproduce).
    """
    keep_days = config.STORAGE["bronze_retention_days"] if days is None else days
    if keep_days < 0:
        raise JobBotError("--days must be zero or more")
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(days=keep_days)
    db = _store(store)
    applications = db.applications_with_company()
    linked = {r.msg_id for r in db.load_replies(all_kinds=True) if reply_engine.linked_to_application(r, applications)}
    linked_shas = db.attachment_shas_for(linked)

    def protected(record: raw_store.RawRecord) -> bool:
        if record.kind == "email":
            return record.query.get("msg_id") in linked
        if record.kind == "attachment":
            return record.sha256 in linked_shas
        return False

    with raw_store.Bronze() as bronze:
        deleted_rows, deleted_files = bronze.prune(cutoff, protected)
    log.info(
        "bronze: pruned %d payloads (%d files) older than %d days; %d linked replies kept",
        deleted_rows,
        deleted_files,
        keep_days,
        len(linked),
    )
    return {"days": keep_days, "rows": deleted_rows, "files": deleted_files, "linked_replies_kept": len(linked)}
