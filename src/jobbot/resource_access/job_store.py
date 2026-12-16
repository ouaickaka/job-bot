"""ResourceAccess: the warehouse (data/warehouse.db). Silver and gold tables, idempotent schema, every query.

Silver (cleaned, conformed, deduplicated, rebuildable from bronze):
  jobs          one row per canonical job; primary_source/primary_ext_id is the posting that represents it
  job_sources   one row per source posting (source, ext_id), linked to its job by job_id
  replies, reply_attachments   parsed job mail and the bronze address of each attachment
Gold (business-ready, keyed by the posting the decision was made for):
  screenings    Jev screening; matches  ATS match and tailored CV; applications  picks, applied dates, outcomes
  arm_stats     the bandit's arm table as last written by write_learning

Job status is a denormalised column kept in step by this module: applied beats the filter gate, the filter gate beats
the Jev screening, and the screening beats 'shortlist'. Filter status (silver) and Jev status (gold) stay separate columns.

Callers keep using (source, ext_id) keys. A job is read through its primary posting; a write through any source key
lands on that job. The sqlite3 module is imported here and in raw_store.py only.
"""

from __future__ import annotations

import difflib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from jobbot.contracts import (
    SHORTLIST,
    ApplicationRecord,
    ApplicationView,
    ArmRow,
    Assessment,
    JobBotError,
    Match,
    Pick,
    Posting,
    Reply,
    Screening,
    StoredAttachment,
    StoredJob,
)
from jobbot.resource_access import identity
from jobbot.utilities import config

SCHEMA = (
    """create table if not exists jobs(
        job_id text primary key, dedup_key text not null, primary_source text, primary_ext_id text,
        first_seen text, origin text not null default 'bronze')""",
    """create table if not exists job_sources(
        job_id text not null, source text not null, ext_id text not null, url text, first_seen text,
        origin text not null default 'bronze', title text, company text, location text, apply_type text,
        salary_lo real, salary_hi real, salary_text text, posted text, description text, spec_text text,
        filter_score int, filter_status text, status text, norm_title text, norm_company text, bucket text,
        primary key(source, ext_id))""",
    "create index if not exists job_sources_job on job_sources(job_id)",
    "create index if not exists job_sources_match on job_sources(norm_company, bucket)",
    """create table if not exists replies(
        msg_id text primary key, origin text not null default 'bronze', received text, sender text, subject text,
        kind text, confidence real, needs_reply real, company text, role text, salary text, interview_when text,
        bonus text, notice_period text, start_date text, attachments text, spec_text text, seen_at text)""",
    """create table if not exists reply_attachments(
        msg_id text not null, position int not null, filename text, kind text, sha256 text, path text, size int,
        primary key(msg_id, position))""",
    """create table if not exists screenings(
        source text not null, ext_id text not null, location_ok real, seniority text, fit real, red_flag real,
        final_score int, status text, screened_at text, primary key(source, ext_id))""",
    """create table if not exists matches(
        source text not null, ext_id text not null, required text, nice text, base_score int, tailored_score int,
        added_terms text, gaps text, pdf_path text, matched_at text, primary key(source, ext_id))""",
    """create table if not exists applications(
        source text not null, ext_id text not null, arm text, pool text, theta real, planned_on text, applied_on text,
        outcome text, outcome_on text, route text, evidence text, primary key(source, ext_id))""",
    "create table if not exists arm_stats(arm text primary key, applied int, positive int, posterior real, computed_at text)",
    """create table if not exists daily_plans(
        planned_on text primary key, created_at text, exploit_candidates int, explore_candidates int)""",
)
# Columns added after a warehouse was first created. CREATE TABLE above has them for new files; this adds them to old ones.
ADDED_COLUMNS = (
    ("applications", "route", "text"),
    ("applications", "evidence", "text"),
    # Silver: the employer's apply address found by following an aggregator link, and the outcome of that attempt.
    ("job_sources", "apply_url", "text"),
    ("job_sources", "apply_status", "text"),
    ("job_sources", "apply_checked", "text"),
)

# One job = its primary posting plus that posting's gold. Column aliases match contracts.StoredJob.
_JOB_COLUMNS = """j.job_id, p.source, p.ext_id, p.title, p.company, p.location, p.url, p.apply_type, p.salary_lo,
    p.salary_hi, p.salary_text, p.posted, p.description, p.spec_text, p.filter_score as score, p.filter_status,
    p.status, p.first_seen, p.apply_url, p.apply_status,
    p.apply_checked, s.final_score, s.location_ok as jev_location, s.seniority as jev_seniority,
    s.fit as jev_fit, s.red_flag as jev_redflag, s.screened_at, m.base_score as ats_score,
    m.tailored_score as ats_score_tailored, m.added_terms as ats_missing_true, m.gaps as ats_gaps,
    m.pdf_path as tailored_cv, m.matched_at as ats_at"""  # fmt: skip
_JOB_FROM = """from jobs j
    join job_sources p on p.source = j.primary_source and p.ext_id = j.primary_ext_id
    left join screenings s on s.source = p.source and s.ext_id = p.ext_id
    left join matches m on m.source = p.source and m.ext_id = p.ext_id"""
_APPLICATION_FROM = """from applications a
    join job_sources ap on ap.source = a.source and ap.ext_id = a.ext_id
    join jobs j on j.job_id = ap.job_id
    join job_sources p on p.source = j.primary_source and p.ext_id = j.primary_ext_id
    left join screenings s on s.source = p.source and s.ext_id = p.ext_id
    left join matches m on m.source = p.source and m.ext_id = p.ext_id"""
_JOB_SELECT = f"select {_JOB_COLUMNS} {_JOB_FROM}"


@dataclass
class LegacySnapshot:
    """Rows of a pre-medallion jobs.db, read without modifying it (see ops_manager.migrate_legacy)."""

    jobs: list[dict[str, Any]] = field(default_factory=list)
    applications: list[dict[str, Any]] = field(default_factory=list)
    replies: list[dict[str, Any]] = field(default_factory=list)


class _LegacyRow(dict):
    """A legacy row: columns added after the original scripts (spec_text, attachments, bonus...) read as None."""

    def __missing__(self, key: str) -> None:
        return None


def read_legacy(path: Path) -> LegacySnapshot:
    uri = f"{Path(path).resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:

        def rows(table: str) -> list[dict[str, Any]]:
            exists = conn.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone()
            return [_LegacyRow(dict(r)) for r in conn.execute(f"select * from {table} order by rowid")] if exists else []

        return LegacySnapshot(jobs=rows("jobs"), applications=rows("applications"), replies=rows("replies"))
    finally:
        conn.close()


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
        apply_url=row["apply_url"],
        apply_status=row["apply_status"] or "",
        apply_checked=row["apply_checked"],
    )


def _posting_job(row: sqlite3.Row) -> StoredJob:
    """One source posting as a StoredJob (no gold): used when a caller asks for a specific source key."""
    return StoredJob(
        source=row["source"],
        ext_id=row["ext_id"],
        title=row["title"] or "",
        company=row["company"] or "",
        location=row["location"] or "",
        url=row["url"],
        apply_type=row["apply_type"] or "",
        status=row["status"] or "",
        score=row["filter_score"],
        description=row["description"] or "",
        spec_text=row["spec_text"] or "",
        salary_text=row["salary_text"] or "",
        salary_lo=row["salary_lo"],
        salary_hi=row["salary_hi"],
        first_seen=row["first_seen"],
        apply_url=row["apply_url"],
        apply_status=row["apply_status"] or "",
        apply_checked=row["apply_checked"],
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
    """Connection to data/warehouse.db (or another path, for tests)."""

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            path = config.warehouse_path()
            legacy = config.legacy_db_path()
            if legacy.exists() and not path.exists():
                raise JobBotError(
                    f"{legacy.name} is from before the medallion layout and is not used any more: run `jobbot migrate-legacy` once"
                )
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        for statement in SCHEMA:
            self._conn.execute(statement)
        for table, column, kind in ADDED_COLUMNS:
            names = {row["name"] for row in self._conn.execute(f"pragma table_info({table})")}
            if column not in names:
                self._conn.execute(f"alter table {table} add column {column} {kind}")
        self._conn.commit()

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

    # --- silver: identity and sources -------------------------------------------

    def _job_id_of(self, key: tuple[str, str]) -> str | None:
        row = self._conn.execute("select job_id from job_sources where source=? and ext_id=?", key).fetchone()
        return row["job_id"] if row else None

    def _matching_job(self, norm_title: str, norm_company: str, bucket: str) -> str | None:
        """The job a new posting belongs to: an exact dedup-key match first, then a fuzzy title match at the same company."""
        exact = self._conn.execute(
            "select job_id from job_sources where norm_title=? and norm_company=? and bucket=? order by job_id limit 1",
            (norm_title, norm_company, bucket),
        ).fetchone()
        if exact is not None:
            return exact["job_id"]
        best: tuple[float, str] | None = None
        for row in self._conn.execute(
            "select job_id, norm_title from job_sources where norm_company=? and bucket=? order by job_id",
            (norm_company, bucket),
        ):
            if identity.titles_match(norm_title, row["norm_title"]):
                ratio = _ratio(norm_title, row["norm_title"])
                if best is None or ratio > best[0]:
                    best = (ratio, row["job_id"])
        return best[1] if best else None

    def insert_job(self, posting: Posting, assessment: Assessment, first_seen: datetime, origin: str = "bronze") -> None:
        """Record one source posting, joining it to its job (new or existing). Idempotent: a known posting is re-scored."""
        if self._job_id_of(posting.key) is not None:
            self.update_assessment(posting.key, assessment.score, assessment.status)
            return
        key, norm_title, norm_company, bucket = identity.dedup_key(posting.title, posting.company, posting.location)
        job_id = self._matching_job(norm_title, norm_company, bucket) or identity.job_id_for(key)
        stamp = first_seen.isoformat()
        self._conn.execute(
            "insert or ignore into jobs(job_id, dedup_key, primary_source, primary_ext_id, first_seen, origin) values(?,?,?,?,?,?)",
            (job_id, key, posting.source, posting.ext_id, stamp, origin),
        )
        self._conn.execute(
            """insert into job_sources(job_id, source, ext_id, url, first_seen, origin, title, company, location, apply_type,
                                       salary_lo, salary_hi, salary_text, posted, description, filter_score, filter_status,
                                       status, norm_title, norm_company, bucket)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                job_id,
                posting.source,
                posting.ext_id,
                posting.url,
                stamp,
                origin,
                posting.title,
                posting.company,
                posting.location,
                posting.apply_type,
                assessment.salary_lo,
                assessment.salary_hi,
                posting.salary_text,
                posting.posted,
                posting.description[:4000],
                assessment.score,
                assessment.status,
                assessment.status,
                norm_title,
                norm_company,
                bucket,
            ),
        )
        self._refresh_job(job_id)

    def update_assessment(self, key: tuple[str, str], score: int | None, status: str) -> None:
        """Re-score one posting (the filter gate only; gold is untouched)."""
        job_id = self._job_id_of(key)
        if job_id is None:
            return
        self._conn.execute("update job_sources set filter_score=?, filter_status=? where source=? and ext_id=?", (score, status, *key))
        self._refresh_job(job_id)

    def _refresh_job(self, job_id: str) -> None:
        """Choose the primary posting and bring every status of the job up to date."""
        rows = self._conn.execute(
            """select p.source, p.ext_id, p.filter_status, p.filter_score, p.first_seen,
                      exists(select 1 from screenings s where s.source=p.source and s.ext_id=p.ext_id) as screened,
                      exists(select 1 from applications a where a.source=p.source and a.ext_id=p.ext_id
                             and a.applied_on is not null) as applied
               from job_sources p where p.job_id=?""",
            (job_id,),
        ).fetchall()
        if not rows:
            return
        candidates = [
            {
                "source": r["source"],
                "ext_id": r["ext_id"],
                "filter_status": r["filter_status"],
                "score": r["filter_score"],
                "first_seen": r["first_seen"],
                "gold": bool(r["screened"] or r["applied"]),
            }
            for r in rows
        ]
        primary = identity.choose_primary(candidates)
        first_seen = min(r["first_seen"] for r in rows)
        self._conn.execute(
            "update jobs set primary_source=?, primary_ext_id=?, first_seen=? where job_id=?",
            (primary["source"], primary["ext_id"], first_seen, job_id),
        )
        self._sync_statuses(job_id, (primary["source"], primary["ext_id"]))

    def _sync_statuses(self, job_id: str, primary: tuple[str, str]) -> None:
        applied_on = self._conn.execute(
            """select min(a.applied_on) from applications a join job_sources p on p.source=a.source and p.ext_id=a.ext_id
               where p.job_id=? and a.applied_on is not null""",
            (job_id,),
        ).fetchone()[0]
        screening = self._conn.execute("select status from screenings where source=? and ext_id=?", primary).fetchone()
        for row in self._conn.execute("select source, ext_id, filter_status from job_sources where job_id=?", (job_id,)).fetchall():
            if applied_on:
                status = f"applied: {applied_on}"
            elif row["filter_status"] != SHORTLIST:
                status = row["filter_status"]
            elif (row["source"], row["ext_id"]) == primary and screening is not None:
                status = screening["status"]
            else:
                status = SHORTLIST
            self._conn.execute("update job_sources set status=? where source=? and ext_id=?", (status, row["source"], row["ext_id"]))

    def find_job(self, key: tuple[str, str]) -> StoredJob | None:
        """The job a key belongs to, read through its primary posting (any source key of the job works)."""
        row = self._conn.execute(
            f"{_JOB_SELECT} where j.job_id = (select job_id from job_sources where source=? and ext_id=?)", key
        ).fetchone()
        return _stored_job(row) if row else None

    def find_posting(self, key: tuple[str, str]) -> StoredJob | None:
        """This exact source posting, without gold (for adverts and replays, which work per source row)."""
        row = self._conn.execute("select * from job_sources where source=? and ext_id=?", key).fetchone()
        return _posting_job(row) if row else None

    def load_rescore_postings(self) -> list[Posting]:
        rows = self._conn.execute(
            """select source, ext_id, title, company, location, url, salary_lo, salary_hi, salary_text, posted,
                      apply_type, description from job_sources"""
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
        # Job creation order: the bandit has always drawn in rowid order, so keep it.
        return [_stored_job(r) for r in self._conn.execute(f"{_JOB_SELECT} order by j.rowid")]

    def set_description(self, key: tuple[str, str], description: str) -> None:
        self._conn.execute("update job_sources set description=? where source=? and ext_id=?", (description, *key))

    def set_apply_link(self, key: tuple[str, str], url: str | None, apply_type: str) -> None:
        self._conn.execute("update job_sources set url=?, apply_type=? where source=? and ext_id=?", (url, apply_type, *key))

    def set_apply_resolution(self, key: tuple[str, str], url: str | None, status: str, checked_at: str) -> None:
        """Record the outcome of following this posting's aggregator link. `url` is kept only when the link resolved."""
        self._conn.execute(
            "update job_sources set apply_url=?, apply_status=?, apply_checked=? where source=? and ext_id=?",
            (url if status == "resolved" else None, status, checked_at, *key),
        )

    def links_to_resolve(self, sources: tuple[str, ...], retry_before: str, limit: int) -> list[StoredJob]:
        """Screened, shortlisted jobs whose primary posting is on one of `sources` (aggregators) and whose apply address is
        unknown: never tried, or tried before `retry_before` with an outcome worth another try (blocked, no_link, error).
        Best score first."""
        marks = ",".join("?" for _ in sources)
        rows = self._conn.execute(
            f"""{_JOB_SELECT} where p.status='shortlist' and s.screened_at is not null and p.source in ({marks})
                and (p.apply_checked is null
                     or (p.apply_status in ('blocked','no_link','error') and p.apply_checked < ?))
                order by s.final_score desc limit ?""",
            (*sources, retry_before, limit),
        )
        return [_stored_job(r) for r in rows]

    def set_job_spec(self, key: tuple[str, str], text: str) -> None:
        self._conn.execute("update job_sources set spec_text=? where source=? and ext_id=?", (text, *key))

    # --- gold: screening and matching -------------------------------------------

    def unscreened_shortlist(self, limit: int) -> list[StoredJob]:
        rows = self._conn.execute(
            f"{_JOB_SELECT} where p.status='shortlist' and s.screened_at is null order by p.filter_score desc limit ?", (limit,)
        )
        return [_stored_job(r) for r in rows]

    def shortlist_for_rescreen(self, limit: int) -> list[StoredJob]:
        """Every job that passed the filter gate, whatever its Jev result: used by rebuild to apply current rules again."""
        rows = self._conn.execute(f"{_JOB_SELECT} where p.filter_status='shortlist' order by p.filter_score desc limit ?", (limit,))
        return [_stored_job(r) for r in rows]

    def save_screening(self, key: tuple[str, str], screening: Screening) -> None:
        self._conn.execute(
            """insert or replace into screenings(source, ext_id, location_ok, seniority, fit, red_flag, final_score, status,
                                                 screened_at)
               values(?,?,?,?,?,?,?,?,datetime('now'))""",
            (
                *key,
                screening.location_ok,
                screening.seniority,
                screening.fit,
                screening.red_flag,
                screening.final_score,
                screening.status,
            ),
        )
        job_id = self._job_id_of(key)
        if job_id is not None:
            self._refresh_job(job_id)

    def screened_shortlist(self) -> list[StoredJob]:
        rows = self._conn.execute(f"{_JOB_SELECT} where p.status='shortlist' and s.screened_at is not null order by s.final_score desc")
        return [_stored_job(r) for r in rows]

    def unmatched_shortlist(self, limit: int) -> list[StoredJob]:
        rows = self._conn.execute(
            f"""{_JOB_SELECT} where p.status='shortlist' and s.screened_at is not null and m.matched_at is null
                and length(coalesce(p.description,''))>300 order by s.final_score desc limit ?""",
            (limit,),
        )
        return [_stored_job(r) for r in rows]

    def rematch_candidates(self, limit: int) -> list[StoredJob]:
        """Every screened job still on the shortlist, matched or not: used by rebuild."""
        rows = self._conn.execute(
            f"""{_JOB_SELECT} where p.status='shortlist' and s.screened_at is not null
                and length(coalesce(p.description,''))>300 order by s.final_score desc limit ?""",
            (limit,),
        )
        return [_stored_job(r) for r in rows]

    def save_match(self, key: tuple[str, str], match: Match) -> None:
        self._conn.execute(
            """insert or replace into matches(source, ext_id, required, nice, base_score, tailored_score, added_terms, gaps,
                                              pdf_path, matched_at)
               values(?,?,?,?,?,?,?,?,?,datetime('now'))""",
            (
                *key,
                json.dumps(match.required),
                json.dumps(match.nice),
                match.base_score,
                match.tailored_score,
                json.dumps(match.added_terms),
                json.dumps(match.gaps),
                match.pdf_path,
            ),
        )

    def matched_shortlist(self) -> list[StoredJob]:
        rows = self._conn.execute(
            f"""{_JOB_SELECT} where p.status='shortlist' and m.matched_at is not null
                order by m.tailored_score desc, s.final_score desc"""
        )
        return [_stored_job(r) for r in rows]

    def shortlist(self) -> list[StoredJob]:
        rows = self._conn.execute(f"{_JOB_SELECT} where p.status='shortlist' order by coalesce(s.final_score, p.filter_score) desc")
        return [_stored_job(r) for r in rows]

    def replace_arm_stats(self, rows: list[ArmRow]) -> None:
        """The bandit's arm table (gold), rewritten whole by write_learning."""
        self._conn.execute("delete from arm_stats")
        self._conn.executemany(
            "insert into arm_stats(arm, applied, positive, posterior, computed_at) values(?,?,?,?,datetime('now'))",
            [(r.arm, r.applied, r.positive, r.posterior) for r in rows],
        )

    # --- gold: applications -----------------------------------------------------

    def application_keys(self) -> set[tuple[str, str]]:
        """The primary posting key of every job that has an application row (what the bandit must not pick again)."""
        return {
            (r["primary_source"], r["primary_ext_id"])
            for r in self._conn.execute(
                """select distinct j.primary_source, j.primary_ext_id from applications a
                   join job_sources ap on ap.source=a.source and ap.ext_id=a.ext_id
                   join jobs j on j.job_id=ap.job_id"""
            )
        }

    def insert_picks(self, picks: list[Pick], today: str) -> None:
        self._conn.executemany(
            """insert or ignore into applications(source, ext_id, arm, pool, theta, planned_on)
               values(?,?,?,?,?,?)""",
            [(p.job.source, p.job.ext_id, p.arm, p.pool, round(p.theta, 4), today) for p in picks],
        )

    def plan_exists(self, planned_on: str) -> bool:
        """True once a day's plan was written, even an empty one. A day with picks from before daily_plans existed also counts."""
        if self._conn.execute("select 1 from daily_plans where planned_on=?", (planned_on,)).fetchone() is not None:
            return True
        return self._conn.execute("select 1 from applications where planned_on=? limit 1", (planned_on,)).fetchone() is not None

    def plan_counts(self, planned_on: str) -> tuple[int, int] | None:
        """The candidate pool sizes the plan was drawn from, or None for a plan written before they were kept."""
        row = self._conn.execute(
            "select exploit_candidates, explore_candidates from daily_plans where planned_on=?", (planned_on,)
        ).fetchone()
        if row is None or row["exploit_candidates"] is None:
            return None
        return row["exploit_candidates"], row["explore_candidates"]

    def record_plan(self, planned_on: str, exploit_count: int, explore_count: int) -> None:
        self._conn.execute(
            """insert or replace into daily_plans(planned_on, created_at, exploit_candidates, explore_candidates)
               values(?,datetime('now'),?,?)""",
            (planned_on, exploit_count, explore_count),
        )

    def applications_with_company(self) -> list[ApplicationRecord]:
        rows = self._conn.execute(
            """select a.source, a.ext_id, p.company, a.applied_on, a.outcome from applications a
               join job_sources p on p.source=a.source and p.ext_id=a.ext_id where a.applied_on is not null"""
        )
        return [ApplicationRecord(r["source"], r["ext_id"], r["company"] or "", r["applied_on"], r["outcome"]) for r in rows]

    def set_outcome(self, key: tuple[str, str], outcome: str, outcome_on: str) -> None:
        """Set the outcome of the application on this posting. A job key with no application on that exact posting
        (a duplicate source of the job was applied to) reaches the job's application instead."""
        cursor = self._conn.execute(
            "update applications set outcome=?, outcome_on=? where source=? and ext_id=?", (outcome, outcome_on, *key)
        )
        if cursor.rowcount == 0:
            self._conn.execute(
                """update applications set outcome=?, outcome_on=? where exists(
                       select 1 from job_sources ap where ap.source=applications.source and ap.ext_id=applications.ext_id
                       and ap.job_id=(select job_id from job_sources where source=? and ext_id=?))""",
                (outcome, outcome_on, *key),
            )

    def outcomes_by_arm(self) -> list[tuple[str, str]]:
        return [(r["arm"], r["outcome"]) for r in self._conn.execute("select arm, outcome from applications where outcome is not null")]

    def applied_companies(self) -> list[str]:
        return [
            r["company"]
            for r in self._conn.execute("select lower(company) as company from job_sources where status like 'applied%'")
            if r["company"]
        ]

    def record_application(self, key: tuple[str, str], arm: str, pool: str, applied_on: str) -> None:
        """Create the application row if it is new (keeping any planned pick), then set the applied date."""
        self._conn.execute("insert or ignore into applications(source, ext_id, arm, pool) values(?,?,?,?)", (*key, arm, pool))
        self._conn.execute("update applications set applied_on=? where source=? and ext_id=?", (applied_on, *key))
        job_id = self._job_id_of(key)
        if job_id is not None:
            self._refresh_job(job_id)

    def mark_applied(self, key: tuple[str, str], applied_on: str) -> None:
        """Record that an application was submitted (the application row must already exist)."""
        self._conn.execute("update applications set applied_on=? where source=? and ext_id=?", (applied_on, *key))
        job_id = self._job_id_of(key)
        if job_id is not None:
            self._refresh_job(job_id)

    def restore_application(self, key: tuple[str, str], row: dict[str, Any]) -> bool:
        """Write an application exactly as it was (used by migrate-legacy). False when its posting is not in the warehouse."""
        if self._job_id_of(key) is None:
            return False
        self._conn.execute(
            """insert or replace into applications(source, ext_id, arm, pool, theta, planned_on, applied_on, outcome, outcome_on)
               values(?,?,?,?,?,?,?,?,?)""",
            (
                *key,
                row.get("arm"),
                row.get("pool"),
                row.get("theta"),
                row.get("planned_on"),
                row.get("applied_on"),
                row.get("outcome"),
                row.get("outcome_on"),
            ),
        )
        self._refresh_job(self._job_id_of(key))
        return True

    def record_submission(self, key: tuple[str, str], *, applied_on: str, route: str, evidence: str, arm: str, pool: str) -> None:
        """An application the apply step submitted: the date, the route and the evidence file. Keeps a planned pick's arm and pool."""
        self._conn.execute("insert or ignore into applications(source, ext_id, arm, pool) values(?,?,?,?)", (*key, arm, pool))
        self._conn.execute(
            "update applications set applied_on=?, route=?, evidence=? where source=? and ext_id=?",
            (applied_on, route, evidence, *key),
        )
        job_id = self._job_id_of(key)
        if job_id is not None:
            self._refresh_job(job_id)
        self._conn.commit()  # at once: the no-repeat gate must see this even if the process stops straight after

    def job_is_applied(self, key: tuple[str, str]) -> bool:
        """True when any posting of this job has an application with an applied date (what the submit gate checks)."""
        return (
            self._conn.execute(
                """select 1 from applications a join job_sources ap on ap.source=a.source and ap.ext_id=a.ext_id
                   where a.applied_on is not null
                   and ap.job_id = (select job_id from job_sources where source=? and ext_id=?) limit 1""",
                key,
            ).fetchone()
            is not None
        )

    def applications_applied_on(self, day: str) -> list[StoredJob]:
        """The jobs applied to on this date (one entry per application): the daily caps count these."""
        rows = self._conn.execute(f"select {_JOB_COLUMNS} {_APPLICATION_FROM} where a.applied_on=? order by a.rowid", (day,))
        return [_stored_job(r) for r in rows]

    def application_exists(self, key: tuple[str, str]) -> bool:
        return (
            self._conn.execute(
                """select 1 from applications a join job_sources ap on ap.source=a.source and ap.ext_id=a.ext_id
                   where ap.job_id = (select job_id from job_sources where source=? and ext_id=?) limit 1""",
                key,
            ).fetchone()
            is not None
        )

    def planned_picks(self, planned_on: str) -> list[Pick]:
        rows = self._conn.execute(
            f"""select {_JOB_COLUMNS}, a.theta as pick_theta, a.pool as pick_pool, a.arm as pick_arm {_APPLICATION_FROM}
                where a.planned_on=? order by a.theta desc""",
            (planned_on,),
        )
        return [Pick(theta=r["pick_theta"], job=_stored_job(r), pool=r["pick_pool"], arm=r["pick_arm"]) for r in rows]

    def applications_view(self) -> list[ApplicationView]:
        rows = self._conn.execute(
            f"""select {_JOB_COLUMNS}, a.planned_on as planned_on, a.applied_on as applied_on, a.outcome as outcome,
                       a.outcome_on as outcome_on, a.pool as pool, a.arm as arm {_APPLICATION_FROM}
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

    # --- silver: replies and attachments ----------------------------------------

    def has_reply(self, msg_id: str) -> bool:
        return self._conn.execute("select 1 from replies where msg_id=?", (msg_id,)).fetchone() is not None

    def save_reply(
        self, reply: Reply, attachments: tuple[StoredAttachment, ...] | list[StoredAttachment] = (), origin: str = "bronze"
    ) -> None:
        cursor = self._conn.execute(
            """insert or ignore into replies(msg_id, origin, received, sender, subject, kind, confidence, needs_reply, company,
                                             role, salary, interview_when, bonus, notice_period, start_date, attachments,
                                             spec_text, seen_at)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))""",
            (
                reply.msg_id,
                origin,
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
        if cursor.rowcount:
            for position, item in enumerate(attachments):
                self._conn.execute(
                    "insert or ignore into reply_attachments(msg_id, position, filename, kind, sha256, path, size) values(?,?,?,?,?,?,?)",
                    (reply.msg_id, position, item.filename, item.kind, item.sha256, item.path, item.size),
                )

    def load_replies(self, *, newest_first: bool = False, all_kinds: bool = False) -> list[Reply]:
        """Job-related replies (kind other than not_job), unless all_kinds is set."""
        where = "" if all_kinds else " where kind != 'not_job'"
        order = " order by received desc" if newest_first else ""
        return [_reply(r) for r in self._conn.execute(f"select * from replies{where}{order}")]

    def attachment_shas_for(self, msg_ids: set[str]) -> set[str]:
        if not msg_ids:
            return set()
        marks = ",".join("?" for _ in msg_ids)
        rows = self._conn.execute(f"select sha256 from reply_attachments where msg_id in ({marks})", tuple(msg_ids))
        return {r["sha256"] for r in rows if r["sha256"]}

    # --- maintenance and reporting ------------------------------------------------

    def refresh_all(self) -> None:
        for row in self._conn.execute("select job_id from jobs").fetchall():
            self._refresh_job(row["job_id"])

    def dump_silver(self) -> dict[str, list[dict[str, Any]]]:
        """Canonical jobs and source rows as plain dicts, sorted. Used to compare two builds of the silver layer."""
        return {
            "jobs": [dict(r) for r in self._conn.execute("select * from jobs order by job_id")],
            "job_sources": [dict(r) for r in self._conn.execute("select * from job_sources order by source, ext_id")],
        }

    def counts(self) -> dict[str, int]:
        queries = {
            "jobs": "select count(*) from jobs",
            "sources": "select count(*) from job_sources",
            "shortlisted": f"select count(*) {_JOB_FROM} where p.status='shortlist'",
            "screened": f"select count(*) {_JOB_FROM} where s.screened_at is not null",
            "matched": f"select count(*) {_JOB_FROM} where m.matched_at is not null",
            "applications": "select count(*) from applications",
            "applied": "select count(*) from applications where applied_on is not null",
            "replies": "select count(*) from replies where kind != 'not_job'",
        }
        return {name: self._conn.execute(sql).fetchone()[0] for name, sql in queries.items()}


def _ratio(first: str, second: str) -> float:
    return difflib.SequenceMatcher(None, first, second).ratio()
