"""Manager: tracking use cases. Read replies, update application outcomes, report what the bandit has learned.

Mail is read-only: mailbox_access never marks, moves or deletes. Attachments are saved only for job-related mail.
"""

from __future__ import annotations

import logging
from datetime import date

from jobbot.contracts import JobBotError, MailMessage, Reply, StoredAttachment
from jobbot.engines import reply_engine, selection_engine
from jobbot.resource_access import attachment_access, decision_access, document_access, job_store, mailbox_access, raw_store, report_access

log = logging.getLogger(__name__)


def _store(store: job_store.JobStore | None) -> job_store.JobStore:
    return store if store is not None else job_store.JobStore()


def ingest_replies(
    days: int = 14,
    dry: bool = False,
    *,
    store: job_store.JobStore | None = None,
    mailbox=mailbox_access,
    decisions=decision_access,
    attachments=attachment_access,
    reports=report_access,
) -> int:
    """Store the job-related mail of the last `days` days. dry=True only lists what would be read."""
    db = _store(store)
    targets = _targets(db)

    def wants_message(message: MailMessage) -> bool:
        return not db.has_reply(message.msg_id) and reply_engine.is_job_mail(message.from_header, message.subject, message.body, targets)

    batch = mailbox.fetch_recent(days, wants_message=wants_message, wants_attachment=reply_engine.accept_attachment)
    job_related = 0
    listed: list[tuple[str, str]] = []
    for message in batch.messages:
        if not wants_message(message):
            continue
        job_related += 1
        if dry:
            listed.append((message.from_header, message.subject))
            continue
        try:
            reply = _ingest_one(db, message, decisions, attachments)
        except Exception:
            log.exception("could not ingest %r, skipping it", message.subject)
            continue
        listed.append((reply.kind, reply.subject))
    log.info("inbox: %d emails in last %d days, %d job-related", batch.total, days, job_related)
    for kind, subject in listed:
        log.info("  %s | %s", kind, subject[:90])
    if not dry:
        reports.write_replies(db.load_replies(newest_first=True))
        log.info("wrote data/replies.md")
    return job_related


def _targets(db: job_store.JobStore) -> set[str]:
    return reply_engine.target_names(db.applied_companies(), document_access.read_manual_application_log())


def replay_replies(
    *,
    store: job_store.JobStore | None = None,
    decisions=decision_access,
    attachments=attachment_access,
    reports=report_access,
) -> int:
    """Rebuild the reply silver rows from the job mail archived in bronze. Known replies are left alone (upsert only)."""
    db = _store(store)
    targets = _targets(db)
    replayed = 0
    for record in raw_store.records("email"):
        message = mailbox_access.parse_raw(raw_store.read(record))
        if db.has_reply(message.msg_id) or not reply_engine.is_job_mail(message.from_header, message.subject, message.body, targets):
            continue
        message.attachments = [a for a in message.attachments if reply_engine.accept_attachment(a)]
        try:
            _ingest_one(db, message, decisions, attachments, copies=False)
        except Exception:
            log.exception("could not replay %r, skipping it", message.subject)
            continue
        replayed += 1
    log.info("replayed %d job emails from bronze", replayed)
    reports.write_replies(db.load_replies(newest_first=True))
    return replayed


def _ingest_one(db: job_store.JobStore, message: MailMessage, decisions, attachments, *, copies: bool = True) -> Reply:
    saved: list[str] = []
    archived: list[StoredAttachment] = []
    notes: list[str] = []
    event = None
    documents: list[tuple[str, str, str]] = []
    for attachment in message.attachments:
        kind = reply_engine.attachment_kind(attachment.filename, attachment.content_type)
        if kind is None:
            continue
        record = attachments.archive(attachment)
        archived.append(StoredAttachment(attachment.filename, kind, record.sha256, record.path, attachment.size))
        if copies:
            saved.append(str(attachments.save(attachment, message.received, message.sender)))
        if kind == "ics":
            event = event or attachments.parse_ics(attachment.data)
            notes.append(f"calendar invite: {event.summary} {event.start or ''}")
        else:
            text = attachments.text_of(kind, attachment.data)
            documents.append((kind, attachment.filename, text))
            notes.append(f"{attachment.filename}: {text[:500]}")

    answers, _cost = decisions.decide(reply_engine.CLASSIFICATION_QUESTIONS, reply_engine.classification_state(message, notes))
    kind, confidence, needs_reply = reply_engine.read_classification(answers)
    info = _extracted(decisions, reply_engine.EXTRACTION_FIELDS, message.body[:5000]) if kind in reply_engine.EXTRACT_KINDS else {}

    offer: dict[str, str | None] = {}
    spec_text: str | None = None
    linked = None
    for doc_kind, filename, text in documents:
        role = reply_engine.attachment_role(kind, doc_kind, filename)
        if role == "offer":
            offer.update(_extracted(decisions, reply_engine.OFFER_FIELDS, text))
        elif role == "spec" and text.strip():
            spec_text = text
            linked = reply_engine.link_spec(info.get("company") or "", text, db.load_all_jobs())
    if linked is not None and spec_text is not None:
        with db.transaction():
            db.set_job_spec(linked.key, spec_text)

    reply = Reply(
        msg_id=message.msg_id,
        received=message.received,
        sender=message.sender,
        subject=message.subject,
        kind=kind,
        confidence=confidence,
        needs_reply=needs_reply,
        company=info.get("company"),
        role=info.get("role"),
        salary=offer.get("salary") or info.get("salary"),
        interview_when=reply_engine.ics_when(event.start, event.end) if event else info.get("when"),
        bonus=offer.get("bonus"),
        notice_period=offer.get("notice_period"),
        start_date=offer.get("start_date"),
        attachments=saved,
        spec_text=spec_text if linked is None else None,
    )
    with db.transaction():
        db.save_reply(reply, archived, origin="bronze")
    return reply


def _extracted(decisions, fields: dict, text: str) -> dict[str, str | None]:
    """Field values from a Clairic extraction. An extraction failure yields no values, never an exception."""
    try:
        answers = decisions.extract(fields, text)
    except Exception as exc:
        log.warning("extraction failed: %s", exc)
        return {}
    return {name: (answers.get(name) or {}).get("value") for name in fields}


def refresh_outcomes(today: str | None = None, *, store: job_store.JobStore | None = None) -> int:
    """Link replies to applications and record success, failure, or leave open. Returns outcomes recorded."""
    today = today or date.today().isoformat()
    db = _store(store)
    replies = db.load_replies()
    recorded = 0
    with db.transaction():
        for application in db.applications_with_company():
            outcome = reply_engine.resolve_outcome(application, replies, today)
            if outcome is not None:
                db.set_outcome(application.key, outcome.outcome, outcome.outcome_on)
                recorded += 1
    log.info("outcomes: %d recorded", recorded)
    return recorded


def write_learning(*, store: job_store.JobStore | None = None, reports=report_access) -> None:
    """The bandit's arm table: arms with outcomes or current candidates, best posterior first."""
    db = _store(store)
    exploit, explore = selection_engine.eligible(db.load_all_jobs(), db.application_keys())
    stats = selection_engine.arm_stats(db.outcomes_by_arm())
    arms = {selection_engine.arm_of(job) for job in (*exploit, *explore)}
    rows = selection_engine.learning_rows(stats, arms)
    with db.transaction():
        db.replace_arm_stats(rows)
    reports.write_learning(rows)
    log.info("wrote data/learning.md")


OUTCOMES = ("success", "failure")


def mark_applied(key: tuple[str, str], applied_on: str, *, store: job_store.JobStore | None = None) -> None:
    """Record that an application was submitted. Idempotent: the same date twice changes nothing."""
    db = _store(store)
    job = db.find_job(key)
    if job is None:
        raise JobBotError(f"no job with id {key[0]}:{key[1]}; use jobs_search to find valid ids")
    with db.transaction():
        db.record_application(key, arm=selection_engine.arm_of(job), pool="manual", applied_on=applied_on)
    log.info("recorded application for %s:%s on %s", key[0], key[1], applied_on)


def set_outcome(key: tuple[str, str], outcome: str, outcome_on: str, *, store: job_store.JobStore | None = None) -> None:
    if outcome not in OUTCOMES:
        raise JobBotError("outcome must be 'success' or 'failure'")
    db = _store(store)
    if not db.application_exists(key):
        raise JobBotError("this job has no application yet; record it first with jobs_record(action='applied')")
    with db.transaction():
        db.set_outcome(key, outcome, outcome_on)
