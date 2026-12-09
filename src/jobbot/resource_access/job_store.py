"""ResourceAccess: the only module that imports sqlite3. Owns the schema, idempotent migrations and every query.

Returns contracts (StoredJob, Reply, ...), never sqlite rows. Job identity is still (source, ext_id).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from jobbot.contracts import (
    ApplicationRecord,
    ApplicationView,
    Assessment,
    Match,
    Pick,
    Posting,
    Reply,
    Screening,
    StoredJob,
)
from jobbot.utilities import config

_JOB_COLUMNS = [
    ("source", "text"), ("ext_id", "text"), ("title", "text"), ("company", "text"), ("location", "text"), ("url", "text"),
    ("salary_lo", "real"), ("salary_hi", "real"), ("salary_text", "text"), ("posted", "text"), ("apply_type", "text"),
    ("score", "int"), ("status", "text"), ("first_seen", "text"), ("description", "text"),
    ("jev_location", "real"), ("jev_seniority", "text"), ("jev_fit", "real"), ("jev_redflag", "real"),
    ("final_score", "real"), ("screened_at", "text"),
    ("ats_required", "text"), ("ats_score", "int"), ("ats_score_tailored", "int"), ("ats_missing_true", "text"),
    ("ats_gaps", "text"), ("tailored_cv", "text"), ("ats_at", "text"), ("spec_text", "text"),
]  # fmt: skip
_APPLICATION_COLUMNS = [
    ("source", "text"), ("ext_id", "text"), ("arm", "text"), ("pool", "text"), ("theta", "real"),
    ("planned_on", "text"), ("applied_on", "text"), ("outcome", "text"), ("outcome_on", "text"),
]  # fmt: skip
_REPLY_COLUMNS = [
    ("msg_id", "text"), ("received", "text"), ("sender", "text"), ("subject", "text"), ("kind", "text"),
    ("confidence", "real"), ("needs_reply", "real"), ("company", "text"), ("role", "text"), ("salary", "text"),
    ("interview_when", "text"), ("seen_at", "text"), ("bonus", "text"), ("notice_period", "text"),
    ("start_date", "text"), ("attachments", "text"), ("spec_text", "text"),
]  # fmt: skip

# Every table, with its full column list and primary key. New columns are added by migrate(), never by ad-hoc ALTERs.
TABLES: dict[str, tuple[list[tuple[str, str]], str]] = {
    "jobs": (_JOB_COLUMNS, "primary key(source, ext_id)"),
    "applications": (_APPLICATION_COLUMNS, "primary key(source, ext_id)"),
    "replies": (_REPLY_COLUMNS, "primary key(msg_id)"),
}


def migrate(conn: sqlite3.Connection) -> None:
    """Create missing tables and add missing columns. Safe to run on every connect."""
    for table, (columns, constraint) in TABLES.items():
        column_sql = ", ".join(f"{name} {kind}" for name, kind in columns)
        conn.execute(f"create table if not exists {table}({column_sql}, {constraint})")
        present = {row["name"] for row in conn.execute(f"pragma table_info({table})")}
        for name, kind in columns:
            if name not in present:
                conn.execute(f"alter table {table} add column {name} {kind}")
    conn.commit()


def _json_list(text: str | None) -> list[str]:
    return json.loads(text) if text else []


def _stored_job(row: sqlite3.Row) -> StoredJob:
    return StoredJob(
        source=row["source"],
        ext_id=row["ext_id"],
        title=row["title"] or "",
        company=row["company"] or "",
        location=row["location"] or "",
        url=row["url"],
        apply_type=row["apply_type"] or "",
        status=row["status"] or "",
        score=row["score"],
        final_score=row["final_score"],
        description=row["description"] or "",
        spec_text=row["spec_text"] or "",
        salary_text=row["salary_text"] or "",
        screened=row["screened_at"] is not None,
        jev_location=row["jev_location"],
        jev_seniority=row["jev_seniority"],
        jev_fit=row["jev_fit"],
        jev_redflag=row["jev_redflag"],
        ats_done=row["ats_at"] is not None,
        ats_score=row["ats_score"],
        ats_score_tailored=row["ats_score_tailored"],
        ats_missing_true=_json_list(row["ats_missing_true"]),
        ats_gaps=_json_list(row["ats_gaps"]),
        tailored_cv=row["tailored_cv"],
        salary_lo=row["salary_lo"],
        salary_hi=row["salary_hi"],
        first_seen=row["first_seen"],
    )


def _reply(row: sqlite3.Row) -> Reply:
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
        attachments=_json_list(row["attachments"]),
        spec_text=row["spec_text"],
    )


class JobStore:
    """Connection to data/jobs.db (or another path, for tests)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else config.DATA_DIR / "jobs.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        migrate(self._conn)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> JobStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Commit on success, roll back on error."""
        try:
            yield
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    # --- jobs ----------------------------------------------------------------

    def find_job(self, key: tuple[str, str]) -> StoredJob | None:
        row = self._conn.execute("select * from jobs where source=? and ext_id=?", key).fetchone()
        return _stored_job(row) if row else None

    def insert_job(self, posting: Posting, assessment: Assessment, first_seen: datetime) -> None:
        self._conn.execute(
            """insert into jobs(source, ext_id, title, company, location, url, salary_lo, salary_hi, salary_text,
                                posted, apply_type, score, status, first_seen, description)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                posting.source,
                posting.ext_id,
                posting.title,
                posting.company,
                posting.location,
                posting.url,
                assessment.salary_lo,
                assessment.salary_hi,
                posting.salary_text,
                posting.posted,
                posting.apply_type,
                assessment.score,
                assessment.status,
                first_seen.isoformat(),
                posting.description[:4000],
            ),
        )

    def update_assessment(self, key: tuple[str, str], score: int | None, status: str) -> None:
        self._conn.execute("update jobs set score=?, status=? where source=? and ext_id=?", (score, status, *key))

    def load_rescore_postings(self) -> list[Posting]:
        rows = self._conn.execute(
            """select source, ext_id, title, company, location, url, salary_lo, salary_hi, salary_text, posted,
                      apply_type, description from jobs"""
        ).fetchall()
        return [
            Posting(
                source=r["source"],
                ext_id=r["ext_id"],
                title=r["title"] or "",
                company=r["company"] or "",
                location=r["location"] or "",
                url=r["url"],
                apply_type=r["apply_type"] or "",
                description=r["description"] or "",
                posted=r["posted"],
                salary_min=r["salary_lo"],
                salary_max=r["salary_hi"],
                salary_text=r["salary_text"] or "",
            )
            for r in rows
        ]

    def load_all_jobs(self) -> list[StoredJob]:
        # No ORDER BY: rowid order is what the bandit has always drawn in, so keep it.
        return [_stored_job(r) for r in self._conn.execute("select * from jobs")]

    def unscreened_shortlist(self, limit: int) -> list[StoredJob]:
        rows = self._conn.execute(
            "select * from jobs where status='shortlist' and screened_at is null order by score desc limit ?", (limit,)
        )
        return [_stored_job(r) for r in rows]

    def set_description(self, key: tuple[str, str], description: str) -> None:
        self._conn.execute("update jobs set description=? where source=? and ext_id=?", (description, *key))

    def set_apply_link(self, key: tuple[str, str], url: str | None, apply_type: str) -> None:
        self._conn.execute("update jobs set url=?, apply_type=? where source=? and ext_id=?", (url, apply_type, *key))

    def set_job_spec(self, key: tuple[str, str], text: str) -> None:
        self._conn.execute("update jobs set spec_text=? where source=? and ext_id=?", (text, *key))

    def save_screening(self, key: tuple[str, str], screening: Screening) -> None:
        self._conn.execute(
            """update jobs set jev_location=?, jev_seniority=?, jev_fit=?, jev_redflag=?, final_score=?, status=?,
                               screened_at=datetime('now') where source=? and ext_id=?""",
            (
                screening.location_ok,
                screening.seniority,
                screening.fit,
                screening.red_flag,
                screening.final_score,
                screening.status,
                *key,
            ),
        )

    def screened_shortlist(self) -> list[StoredJob]:
        rows = self._conn.execute("select * from jobs where status='shortlist' and screened_at is not null order by final_score desc")
        return [_stored_job(r) for r in rows]

    def unmatched_shortlist(self, limit: int) -> list[StoredJob]:
        rows = self._conn.execute(
            """select * from jobs where status='shortlist' and screened_at is not null and ats_at is null
               and length(coalesce(description,''))>300 order by final_score desc limit ?""",
            (limit,),
        )
        return [_stored_job(r) for r in rows]

    def save_match(self, key: tuple[str, str], match: Match) -> None:
        self._conn.execute(
            """update jobs set ats_required=?, ats_score=?, ats_score_tailored=?, ats_missing_true=?, ats_gaps=?,
                               tailored_cv=?, ats_at=datetime('now') where source=? and ext_id=?""",
            (
                json.dumps({"required": match.required, "nice": match.nice}),
                match.base_score,
                match.tailored_score,
                json.dumps(match.added_terms),
                json.dumps(match.gaps),
                match.pdf_path,
                *key,
            ),
        )

    def matched_shortlist(self) -> list[StoredJob]:
        rows = self._conn.execute(
            """select * from jobs where ats_at is not null and status='shortlist'
               order by ats_score_tailored desc, final_score desc"""
        )
        return [_stored_job(r) for r in rows]

    # --- applications ----------------------------------------------------------

    def application_keys(self) -> set[tuple[str, str]]:
        return {(r["source"], r["ext_id"]) for r in self._conn.execute("select source, ext_id from applications")}

    def insert_picks(self, picks: list[Pick], today: str) -> None:
        self._conn.executemany(
            """insert or ignore into applications(source, ext_id, arm, pool, theta, planned_on)
               values(?,?,?,?,?,?)""",
            [(p.job.source, p.job.ext_id, p.arm, p.pool, round(p.theta, 4), today) for p in picks],
        )

    def applications_with_company(self) -> list[ApplicationRecord]:
        rows = self._conn.execute(
            """select a.source, a.ext_id, j.company, a.applied_on, a.outcome from applications a
               join jobs j using(source, ext_id) where a.applied_on is not null"""
        )
        return [ApplicationRecord(r["source"], r["ext_id"], r["company"] or "", r["applied_on"], r["outcome"]) for r in rows]

    def mark_applied(self, key: tuple[str, str], applied_on: str) -> None:
        """Record that an application was submitted (the application row must already exist)."""
        self._conn.execute("update applications set applied_on=? where source=? and ext_id=?", (applied_on, *key))

    def set_outcome(self, key: tuple[str, str], outcome: str, outcome_on: str) -> None:
        self._conn.execute("update applications set outcome=?, outcome_on=? where source=? and ext_id=?", (outcome, outcome_on, *key))

    def outcomes_by_arm(self) -> list[tuple[str, str]]:
        return [(r["arm"], r["outcome"]) for r in self._conn.execute("select arm, outcome from applications where outcome is not null")]

    def applied_companies(self) -> list[str]:
        return [
            r["company"]
            for r in self._conn.execute("select lower(company) as company from jobs where status like 'applied%'")
            if r["company"]
        ]

    # --- replies ---------------------------------------------------------------

    def has_reply(self, msg_id: str) -> bool:
        return self._conn.execute("select 1 from replies where msg_id=?", (msg_id,)).fetchone() is not None

    def save_reply(self, reply: Reply) -> None:
        self._conn.execute(
            """insert or ignore into replies(msg_id, received, sender, subject, kind, confidence, needs_reply, company,
                                             role, salary, interview_when, bonus, notice_period, start_date,
                                             attachments, spec_text, seen_at)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))""",
            (
                reply.msg_id,
                reply.received,
                reply.sender,
                reply.subject,
                reply.kind,
                reply.confidence,
                reply.needs_reply,
                reply.company,
                reply.role,
                reply.salary,
                reply.interview_when,
                reply.bonus,
                reply.notice_period,
                reply.start_date,
                json.dumps(reply.attachments),
                reply.spec_text,
            ),
        )

    def load_replies(self, *, newest_first: bool = False) -> list[Reply]:
        """Job-related replies (kind other than not_job)."""
        order = " order by received desc" if newest_first else ""
        rows = self._conn.execute(f"select * from replies where kind != 'not_job'{order}")
        return [_reply(r) for r in rows]

    # --- views and writes used by the query and tracking managers ------------------

    def shortlist(self) -> list[StoredJob]:
        rows = self._conn.execute("select * from jobs where status='shortlist' order by coalesce(final_score, score) desc")
        return [_stored_job(r) for r in rows]

    def planned_picks(self, planned_on: str) -> list[Pick]:
        rows = self._conn.execute(
            """select j.*, a.theta as pick_theta, a.pool as pick_pool, a.arm as pick_arm
               from applications a join jobs j on j.source=a.source and j.ext_id=a.ext_id
               where a.planned_on=? order by a.theta desc""",
            (planned_on,),
        )
        return [Pick(theta=r["pick_theta"], job=_stored_job(r), pool=r["pick_pool"], arm=r["pick_arm"]) for r in rows]

    def applications_view(self) -> list[ApplicationView]:
        rows = self._conn.execute(
            """select j.*, a.planned_on as planned_on, a.applied_on as applied_on, a.outcome as outcome,
                      a.outcome_on as outcome_on, a.pool as pool, a.arm as arm
               from applications a join jobs j on j.source=a.source and j.ext_id=a.ext_id
               order by coalesce(a.applied_on, a.planned_on) desc"""
        )
        return [
            ApplicationView(
                job=_stored_job(r),
                planned_on=r["planned_on"],
                applied_on=r["applied_on"],
                outcome=r["outcome"],
                outcome_on=r["outcome_on"],
                pool=r["pool"],
                arm=r["arm"],
            )
            for r in rows
        ]

    def application_exists(self, key: tuple[str, str]) -> bool:
        return self._conn.execute("select 1 from applications where source=? and ext_id=?", key).fetchone() is not None

    def record_application(self, key: tuple[str, str], arm: str, pool: str, applied_on: str) -> None:
        """Create the application row if it is new (keeping any planned pick), then set the applied date."""
        self._conn.execute("insert or ignore into applications(source, ext_id, arm, pool) values(?,?,?,?)", (*key, arm, pool))
        self._conn.execute("update applications set applied_on=? where source=? and ext_id=?", (applied_on, *key))

    def set_status(self, key: tuple[str, str], status: str) -> None:
        self._conn.execute("update jobs set status=? where source=? and ext_id=?", (status, *key))

    def counts(self) -> dict[str, int]:
        queries = {
            "jobs": "select count(*) from jobs",
            "shortlisted": "select count(*) from jobs where status='shortlist'",
            "screened": "select count(*) from jobs where screened_at is not null",
            "matched": "select count(*) from jobs where ats_at is not null",
            "applications": "select count(*) from applications",
            "applied": "select count(*) from applications where applied_on is not null",
            "replies": "select count(*) from replies where kind != 'not_job'",
        }
        return {name: self._conn.execute(sql).fetchone()[0] for name, sql in queries.items()}
