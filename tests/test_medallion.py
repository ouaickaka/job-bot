"""Medallion layers: bronze (raw, content-addressed), silver (deduplicated jobs), gold (decisions and applications).

Offline throughout: HTTP goes through httpx.MockTransport, mail is built in memory, and every path is under tmp_path.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

import httpx
import pytest

from jobbot.contracts import Advert, JobBotError, OfflineError, Reply, Screening, StoredAttachment
from jobbot.engines import filtering_engine, reply_engine
from jobbot.managers import ops_manager, search_manager, tracking_manager
from jobbot.resource_access import advert_access, decision_access, document_access, identity, mailbox_access, postings_access, raw_store
from jobbot.resource_access.job_store import JobStore
from jobbot.utilities import config, http
from tests.conftest import NOW, posting

INVITE = b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=Europe/London:20260512T100000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"


@pytest.fixture(autouse=True)
def no_personal_application_log(monkeypatch):
    """The owner's hand-kept application log is never read by tests (it would make them depend on the machine)."""
    monkeypatch.setattr(document_access, "read_manual_application_log", lambda: None)


# --- helpers -------------------------------------------------------------------------


def _assess_and_insert(db: JobStore, *postings) -> None:
    """What discover does for each posting, without the network."""
    for item in postings:
        db.insert_job(item, filtering_engine.assess(item), NOW)


def _job_id(db: JobStore, key: tuple[str, str]) -> str:
    return db._job_id_of(key)


# --- identity (silver) -----------------------------------------------------------------


def test_the_dedup_key_ignores_wording_that_sources_add():
    assert (
        identity.dedup_key("AI Engineer", "Acme Ltd", "United Kingdom (Remote)")[0]
        == identity.dedup_key("AI Engineer (Remote)", "ACME LIMITED", "Wolverhampton (Remote)")[0]
    )
    assert identity.norm_title("AI Engineer - remote, UK") == "ai engineer"
    assert identity.location_bucket("") == "uk"
    assert identity.location_bucket("Boston, MA, United States") == "other:boston ma united states"


def test_fuzzy_title_matching_joins_typos_but_not_different_seniority():
    assert identity.titles_match("ai engineer", "ai enginer")  # ratio 0.95
    assert not identity.titles_match("lead ai engineer", "ai engineer")  # a different role, not a typo
    assert identity.job_id_for("a|b|uk") == hashlib.sha1(b"a|b|uk").hexdigest()


# --- dedup across sources ------------------------------------------------------------------


def test_linkedin_reed_and_agency_copies_of_one_role_become_one_job_with_three_sources(store):
    linkedin = posting(source="linkedin", ext_id="111", title="AI Engineer", company="Acme Ltd", location="United Kingdom (Remote)")
    reed = posting(source="reed", ext_id="222", title="AI Engineer (Remote)", company="ACME LIMITED", location="Wolverhampton (Remote)")
    agency = posting(source="adzuna", ext_id="333", title="AI Engineer - remote, UK", company="Acme", location="UK")
    architect = posting(source="reed", ext_id="444", title="AI Architect", company="Acme Ltd", location="Wolverhampton")
    _assess_and_insert(store, linkedin, reed, agency, architect)

    counts = store.counts()
    assert counts["sources"] == 4
    assert counts["jobs"] == 2  # the three copies are one job; the architect role is another
    job_id = _job_id(store, linkedin.key)
    assert _job_id(store, reed.key) == _job_id(store, agency.key) == job_id
    with store._conn as conn:
        sources = conn.execute("select source, ext_id from job_sources where job_id=? order by source", (job_id,)).fetchall()
    assert [tuple(row) for row in sources] == [("adzuna", "333"), ("linkedin", "111"), ("reed", "222")]
    # Every source key addresses the job. The primary posting is the best-scored one (Reed's local posting here).
    assert store.find_job(linkedin.key).key == reed.key


def test_a_typo_in_the_title_at_the_same_company_still_joins_the_job(store):
    _assess_and_insert(
        store,
        posting(source="reed", ext_id="1", title="AI Engineer", company="Acme"),
        posting(source="linkedin", ext_id="2", title="AI Enginer", company="Acme"),
    )
    assert store.counts()["jobs"] == 1


def test_lead_and_plain_titles_at_one_company_stay_separate(store):
    _assess_and_insert(
        store,
        posting(ext_id="1", title="AI Engineer", company="Acme"),
        posting(ext_id="2", title="Lead AI Engineer", company="Acme"),
    )
    assert store.counts()["jobs"] == 2


def test_an_outcome_recorded_against_a_duplicate_source_reaches_the_job_application(store):
    linkedin = posting(source="linkedin", ext_id="111", title="AI Engineer", company="Acme Ltd", location="Remote UK")
    reed = posting(source="reed", ext_id="222", title="AI Engineer", company="Acme", location="Wolverhampton")
    _assess_and_insert(store, linkedin, reed)
    store.record_application(reed.key, arm="engineer|senior|board", pool="manual", applied_on="2026-05-01")  # the duplicate
    store.set_outcome(linkedin.key, "success", "2026-05-09")  # set through the job's primary key
    assert store.outcomes_by_arm() == [("engineer|senior|board", "success")]


def test_reads_and_writes_through_a_source_key_reach_the_same_job(store):
    linkedin = posting(source="linkedin", ext_id="111", title="AI Engineer", company="Acme Ltd", location="Remote UK")
    reed = posting(source="reed", ext_id="222", title="AI Engineer", company="Acme", location="Wolverhampton")
    _assess_and_insert(store, linkedin, reed)
    store.save_screening(linkedin.key, _screening())
    assert store.find_job(reed.key).screened  # the screening is on the primary posting, read through either key


# --- bronze: content addressing ------------------------------------------------------------


# --- decision cache ----------------------------------------------------------------------------


# --- rebuild: silver is reproduced from bronze --------------------------------------------------


def _reed_handler(request):
    if request.url.path.endswith("/jobs/5"):
        return httpx.Response(
            200,
            json={
                "jobDescription": "<p>" + "Full advert: Python, LLM agents and Terraform. " * 40 + "</p>",
                "externalUrl": "https://boards.greenhouse.io/acme/jobs/9",
                "jobUrl": "https://reed/5",
            },
        )
    return httpx.Response(
        200,
        json={
            "results": [
                {"jobId": 5, "jobTitle": "AI Engineer", "employerName": "Acme Ltd", "locationName": "Wolverhampton",
                 "date": "08/05/2026", "minimumSalary": 60000, "maximumSalary": 75000, "jobUrl": "https://reed/5",
                 "jobDescription": "<p>Short.</p>"},
                {"jobId": 6, "jobTitle": "AI Engineer (Remote)", "employerName": "ACME LIMITED", "locationName": "Remote",
                 "date": "09/05/2026", "minimumSalary": 60000, "maximumSalary": 75000, "jobUrl": "https://reed/6",
                 "jobDescription": "<p>Also short.</p>"},
            ]
        },
    )  # fmt: skip


def _live_discover_and_screen_adverts(db: JobStore, secrets_setter) -> None:
    secrets_setter("reed", "RKEY\n")
    transport = httpx.MockTransport(_reed_handler)
    batch = http.run(lambda gw: postings_access.fetch_postings(gw, ["reed"], NOW), transport=transport)
    _assess_and_insert(db, *batch.postings)
    stored = [db.find_posting(p.key) for p in batch.postings]
    adverts = http.run(lambda gw: advert_access.fetch_adverts(gw, stored[:1]), transport=transport)
    for job, advert in zip(stored[:1], adverts, strict=True):  # what screen() does with a fetched advert
        if advert.apply_type is not None:
            db.set_apply_link(job.key, advert.url, advert.apply_type)
        if advert.description and advert.description != job.description:
            db.set_description(job.key, advert.description)


def test_rebuild_from_bronze_reproduces_the_silver_layer_exactly(store, data_dir, secrets, monkeypatch):
    monkeypatch.setitem(config.SEARCH, "keywords", ["AI Engineer"])  # one keyword: two Reed searches, same two postings
    _live_discover_and_screen_adverts(store, secrets)
    live = store.dump_silver()
    assert len(live["job_sources"]) == 2 and store.counts()["jobs"] == 1  # the two Reed postings are one job
    assert any(row["description"].startswith("Full advert") for row in live["job_sources"])

    rebuilt = JobStore(data_dir / "rebuilt.db")
    report = ops_manager.replay_silver(store=rebuilt)
    assert report["adverts"] == 1 and report["postings"] >= 2
    assert rebuilt.dump_silver() == live  # the same jobs, sources, descriptions, links and first-seen times

    ops_manager.replay_silver(store=rebuilt)  # replaying again changes nothing (upsert only)
    assert rebuilt.dump_silver() == live
    rebuilt.close()


def test_replaying_job_mail_rebuilds_the_reply_and_its_attachment_from_the_archive(store, data_dir):
    raw = _job_mail_bytes()
    raw_store.record("email", "icloud", raw, ext="eml", query={"msg_id": "<invite@acme>"}, fetched_at=NOW)

    tracking_manager.replay_replies(store=store, decisions=_Classifier())

    replies = store.load_replies()
    assert [r.msg_id for r in replies] == ["<invite@acme>"]
    assert replies[0].interview_when == "2026-05-12 10:00 Europe/London"
    assert replies[0].attachments == []  # a replay archives attachments; it does not write copies under data/attachments
    rows = store._conn.execute("select filename, kind, sha256, path from reply_attachments").fetchall()
    assert [(r["filename"], r["kind"]) for r in rows] == [("invite.ics", "ics")]
    assert rows[0]["sha256"] == hashlib.sha256(INVITE).hexdigest()
    assert store.counts()["replies"] == 1


def test_a_second_replay_does_not_duplicate_replies(store, data_dir):
    raw_store.record("email", "icloud", _job_mail_bytes(), ext="eml", query={"msg_id": "<invite@acme>"}, fetched_at=NOW)
    tracking_manager.replay_replies(store=store, decisions=_Classifier())
    assert tracking_manager.replay_replies(store=store, decisions=_Classifier()) == 0
    assert store.counts()["replies"] == 1


def test_rebuild_rederives_a_screening_from_a_recorded_decision_with_no_network(store, data_dir, secrets):
    secrets("openrouter", "OR-KEY\n")
    description = "Python and LLM agents, a senior role, remote UK. " * 12
    job = posting(ext_id="1", title="Senior AI Engineer", company="Acme", description=description)
    _assess_and_insert(store, job)
    answers = {
        "location_ok": {"noul": 0.9},
        "seniority": {"choice": "senior"},
        "fit": {"score": 3.0},
        "red_flag": {"noul": 0.1},
    }
    calls = []

    def provider(request):
        calls.append(1)
        return httpx.Response(200, json={"answers": answers, "usage": {"cost": 0.00002}})

    # The original screening: screen() asks for exactly this request, and the answer is recorded in bronze.
    from jobbot.engines import screening_engine

    stored = store.find_job(job.key)
    question_set = screening_engine.QUESTIONS
    state = screening_engine.build_state(stored, description)
    http.run(
        lambda gw: decision_access.decide_many(gw, [(question_set, state)]),
        transport=httpx.MockTransport(provider),
    )
    assert len(calls) == 1

    class Adverts:
        async def fetch_adverts(self, gateway, rows):
            return [advert_access.Advert(row.description) for row in rows]

    # The rebuild: offline, rules applied again, the answer comes from bronze. The provider is never called.
    with http.use_policy(http.Policy(offline=True)):
        saved = search_manager.screen(store=store, adverts=Adverts(), decisions=decision_access, rescreen=True)
    assert saved == 1 and len(calls) == 1
    rebuilt = store.find_job(job.key)
    assert rebuilt.screened and rebuilt.jev_seniority == "senior"
    assert rebuilt.final_score == screening_engine.combine(stored.score, answers).final_score


def test_rescreen_keeps_a_stored_screening_when_bronze_has_no_answer(store, data_dir):
    _assess_and_insert(store, posting(ext_id="1", title="AI Engineer", company="Acme", description="x" * 400))
    store.save_screening(("adzuna", "1"), _screening())
    before = store.find_job(("adzuna", "1"))

    class NoAnswers:
        async def decide_many(self, gateway, requests):
            return [OfflineError("not in bronze") for _ in requests]

    class Adverts:
        async def fetch_adverts(self, gateway, jobs):
            return [Advert(job.description) for job in jobs]

    search_manager.screen(store=store, adverts=Adverts(), decisions=NoAnswers(), rescreen=True)
    after = store.find_job(("adzuna", "1"))
    assert (after.status, after.final_score) == (before.status, before.final_score)


# --- migrate-legacy -------------------------------------------------------------------------------

LEGACY_JOB_COLUMNS = (
    "source text, ext_id text, title text, company text, location text, url text, salary_lo real, salary_hi real, "
    "salary_text text, posted text, apply_type text, score int, status text, first_seen text, description text, "
    "jev_location real, jev_seniority text, jev_fit real, jev_redflag real, final_score real, screened_at text, "
    "ats_required text, ats_score int, ats_score_tailored int, ats_missing_true text, ats_gaps text, tailored_cv text, "
    "ats_at text, spec_text text, primary key(source, ext_id)"
)  # the pre-medallion jobs table, column for column
LEGACY_APPLICATION_COLUMNS = (
    "source text, ext_id text, arm text, pool text, theta real, planned_on text, applied_on text, outcome text, "
    "outcome_on text, primary key(source, ext_id)"
)
LEGACY_REPLY_COLUMNS = (
    "msg_id text primary key, received text, sender text, subject text, kind text, confidence real, needs_reply real, "
    "company text, role text, salary text, interview_when text, seen_at text, bonus text, notice_period text, "
    "start_date text, attachments text, spec_text text"
)


def _legacy_database(path: Path) -> Path:
    db = sqlite3.connect(path)
    db.execute(f"create table jobs({LEGACY_JOB_COLUMNS})")
    db.execute(f"create table applications({LEGACY_APPLICATION_COLUMNS})")
    db.execute(f"create table replies({LEGACY_REPLY_COLUMNS})")
    jobs = [
        # source, ext_id, title, company, location, status, score, screened_at, final_score, jev status fields, ats
        ("adzuna", "1", "AI Engineer", "Acme Ltd", "Remote UK", "applied: 2026-05-01", 72, "2026-05-01", 110, 1),
        ("reed", "2", "Head of AI", "Beta Works", "Wolverhampton", "shortlist", 66, None, None, 0),
        ("reed", "3", "Accountant", "Gamma", "Leeds", "filtered:title", None, None, None, 0),
        ("adzuna", "4", "AI Engineer", "Delta", "Remote UK", "filtered:jev_redflag", 60, "2026-05-02", 40, 0),
    ]
    for source, ext, title, company, location, status, score, screened, final, has_match in jobs:
        db.execute(
            """insert into jobs(source, ext_id, title, company, location, url, apply_type, score, status, first_seen,
                                description, screened_at, final_score, jev_location, jev_seniority, jev_fit, jev_redflag,
                                ats_score, ats_score_tailored, ats_missing_true, ats_gaps, ats_required, tailored_cv, ats_at,
                                salary_text, spec_text)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,0.9,'senior',3.0,0.1,?,?,?,?,?,?,?,?,?)""",
            (
                source, ext, title, company, location, f"https://example.test/{ext}", "external", score, status,
                "2026-05-01T09:00:00+00:00", "Python and LLM agents for the role. " * 12, screened, final,
                88 if has_match else None, 92 if has_match else None, json.dumps(["Docker"]), json.dumps(["kubernetes"]),
                json.dumps({"required": ["Python"], "nice": []}), "/data/cvs/acme.pdf" if has_match else None,
                "2026-05-01 10:00:00" if has_match else None, "£70k", "Spec text" if ext == "1" else None,
            ),
        )  # fmt: skip
    db.execute(
        "insert into applications(source, ext_id, arm, pool, theta, planned_on, applied_on, outcome, outcome_on) "
        "values('adzuna','1','engineer|senior|board','best_match',0.7,'2026-05-01','2026-05-01','success','2026-05-04')"
    )
    db.execute(
        "insert into applications(source, ext_id, arm, pool, theta, planned_on) "
        "values('reed','2','head_of|senior|board','best_match',0.4,'2026-05-02')"
    )
    db.execute(
        "insert into replies(msg_id, received, sender, subject, kind, company, attachments) values(?,?,?,?,?,?,?)",
        ("<r1>", "2026-05-03T09:00:00", "hr@acme.co.uk", "Interview", "interview", "Acme Ltd", json.dumps(["/data/attachments/x.ics"])),
    )
    db.commit()
    db.close()
    return path


def test_migrate_legacy_keeps_shortlist_and_application_counts_and_is_idempotent(store, data_dir):
    legacy = _legacy_database(data_dir / "jobs.db")
    before = legacy.read_bytes()

    report = ops_manager.migrate_legacy(legacy, warehouse=store)
    assert report["legacy"] == {"jobs": 4, "shortlisted": 1, "applications": 2, "replies": 1}
    assert report["warehouse"]["shortlisted"] == report["legacy"]["shortlisted"]
    assert report["warehouse"]["applications"] == 2 and report["warehouse"]["applied"] == 1
    assert report["applications_without_a_posting"] == 0
    assert store.outcomes_by_arm() == [("engineer|senior|board", "success")]
    assert store.find_job(("adzuna", "1")).screened and store.find_job(("adzuna", "1")).ats_done
    assert store.find_job(("adzuna", "4")).status == "filtered:jev_redflag"  # a Jev filter survives the migration
    assert store.find_job(("reed", "3")).status == "filtered:title"
    assert legacy.read_bytes() == before  # the old file is read, never written

    first = store.dump_silver()
    assert ops_manager.migrate_legacy(legacy, warehouse=store)["warehouse"] == report["warehouse"]
    assert store.dump_silver() == first  # idempotent

    assert store.find_job(("adzuna", "1")).tailored_cv == "/data/cvs/acme.pdf"
    assert store.load_replies()[0].company == "Acme Ltd"


def test_migrate_legacy_refuses_a_missing_file(store, data_dir):
    with pytest.raises(JobBotError, match="nothing to migrate"):
        ops_manager.migrate_legacy(data_dir / "absent.db", warehouse=store)


# --- prune ----------------------------------------------------------------------------------------


def test_prune_keeps_emails_and_attachments_linked_to_applications(store, data_dir):
    old = NOW - timedelta(days=200)
    linked_mail = raw_store.record("email", "icloud", _job_mail_bytes(), ext="eml", query={"msg_id": "<acme>"}, fetched_at=old)
    attachment = raw_store.record("attachment", "icloud", INVITE, ext="ics", query={"filename": "invite.ics"}, fetched_at=old)
    unlinked_mail = raw_store.record("email", "icloud", b"newsletter", ext="eml", query={"msg_id": "<digest>"}, fetched_at=old)
    unlinked_attachment = raw_store.record(
        "attachment", "icloud", b"%PDF-1.4 digest", ext="pdf", query={"filename": "d.pdf"}, fetched_at=old
    )
    raw_store.record("decision", "openrouter", b'{"x":1}', ext="json", fetched_at=old, request_key="k1")

    _assess_and_insert(store, posting(ext_id="1", title="AI Engineer", company="Acme Ltd"))
    store.record_application(("adzuna", "1"), arm="engineer|senior|board", pool="manual", applied_on="2026-01-10")
    store.save_reply(
        Reply("<acme>", "2026-02-01T10:00:00", "hr@acme.co.uk", "Interview", "interview", company="Acme Ltd"),
        [StoredAttachment("invite.ics", "ics", attachment.sha256, attachment.path, 10)],
    )
    store.save_reply(Reply("<digest>", "2026-02-01T11:00:00", "news@example.com", "Digest", "not_job"), [])

    report = ops_manager.prune_bronze(90, now=NOW, store=store)
    assert report["linked_replies_kept"] == 1
    remaining = {(r.kind, r.query.get("msg_id") or r.query.get("filename") or r.request_key) for r in raw_store.records()}
    assert ("email", "<acme>") in remaining
    assert ("attachment", "invite.ics") in remaining
    assert ("email", "<digest>") not in remaining
    assert ("attachment", "d.pdf") not in remaining
    assert ("decision", "k1") not in remaining  # old provider answers are not protected
    assert not unlinked_mail.file.exists() and not unlinked_attachment.file.exists()
    assert linked_mail.file.exists() and attachment.file.exists()


def test_prune_default_comes_from_config_and_recent_payloads_stay(store, data_dir):
    assert config.STORAGE["bronze_retention_days"] == 90
    recent = raw_store.record("posting", "reed", b"[]", ext="json", fetched_at=NOW - timedelta(days=5), query={"k": 1})
    old = raw_store.record("posting", "reed", b"[1]", ext="json", fetched_at=NOW - timedelta(days=120), query={"k": 2})
    report = ops_manager.prune_bronze(now=NOW, store=store)
    assert report["days"] == 90 and report["rows"] == 1
    assert recent.file.exists() and not old.file.exists()


# --- helpers used above ------------------------------------------------------------------------------


def _screening():
    return Screening(0.9, "senior", 3.0, 0.1, 110, "shortlist")


def _job_mail_bytes() -> bytes:
    message = EmailMessage()
    message["Message-ID"] = "<invite@acme>"
    message["From"] = "HR <hr@acme.co.uk>"
    message["Date"] = "Mon, 04 May 2026 10:00:00 +0000"
    message["Subject"] = "Interview for your application"
    message.set_content("Thanks for your application. Interview next steps.")
    message.add_attachment(INVITE, maintype="text", subtype="calendar", filename="invite.ics")
    return message.as_bytes()


class _Classifier:
    def decide(self, questions, state):
        return {"kind": {"choice": "interview", "confidence": 0.9}, "needs_reply": {"noul": 0.7}}, 0.0

    def extract(self, fields, text):
        raise RuntimeError("extraction not needed in this test")


def test_parse_raw_reads_back_what_the_fetch_archived():
    message = mailbox_access.parse_raw(_job_mail_bytes())
    assert message.msg_id == "<invite@acme>" and message.sender == "hr@acme.co.uk"
    assert [a.filename for a in message.attachments] == ["invite.ics"]
    assert reply_engine.attachment_kind("invite.ics", "text/calendar") == "ics"


def test_migrate_legacy_accepts_the_original_script_schema(tmp_path):
    """The first scripts' jobs.db lacked later columns (spec_text, replies.attachments...); migration must still work."""
    import sqlite3

    from jobbot.managers import ops_manager
    from jobbot.resource_access import job_store

    legacy = tmp_path / "jobs.db"
    con = sqlite3.connect(legacy)
    con.execute(
        "create table jobs(source text, ext_id text, title text, company text, location text, url text, salary_lo real,"
        " salary_hi real, salary_text text, posted text, apply_type text, score int, status text, first_seen text,"
        " description text, jev_location real, jev_seniority text, jev_fit real, jev_redflag real, final_score real,"
        " screened_at text, ats_required text, ats_score int, ats_score_tailored int, ats_missing_true text, ats_gaps text,"
        " tailored_cv text, ats_at text, primary key(source, ext_id))"
    )
    con.execute(
        "insert into jobs(source, ext_id, title, company, location, url, apply_type, score, status, first_seen, description)"
        " values('linkedin','1','Senior AI Engineer','Acme','United Kingdom (Remote)','u',"
        "'linkedin_easy_apply',90,'shortlist','2026-12-01','advert')"
    )
    con.execute(
        "create table applications(source text, ext_id text, arm text, pool text, theta real, planned_on text, applied_on text,"
        " outcome text, outcome_on text, primary key(source, ext_id))"
    )
    con.execute(
        "insert into applications(source, ext_id, arm, pool, planned_on, applied_on) "
        " values('linkedin','1','a','manual','2026-12-09','2026-12-09')"
    )
    con.commit()
    con.close()
    warehouse = job_store.JobStore(tmp_path / "warehouse.db")
    first = ops_manager.migrate_legacy(legacy, warehouse=warehouse)
    second = ops_manager.migrate_legacy(legacy, warehouse=warehouse)
    assert first["warehouse"]["jobs"] == 1 and first["warehouse"]["applications"] == 1
    assert second["warehouse"] == first["warehouse"]  # idempotent
