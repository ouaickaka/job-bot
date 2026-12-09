"""Resource tests: the job store. Real sqlite in tmp_path. Covers migration, named-column writes and round trips."""

import sqlite3

import pytest

from jobbot.contracts import Assessment, JobBotError, Pick, Reply
from jobbot.resource_access.job_store import JobStore
from tests.conftest import job, posting


def test_a_legacy_jobs_db_blocks_the_warehouse_until_it_is_migrated(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    legacy = sqlite3.connect(data_dir / "jobs.db")
    legacy.execute("create table jobs(source text, ext_id text, title text, status text, score int, primary key(source, ext_id))")
    legacy.commit()
    legacy.close()

    with pytest.raises(JobBotError, match="migrate-legacy"):
        JobStore()  # the default path refuses to start on an un-migrated data/jobs.db
    with JobStore(data_dir / "warehouse.db") as explicit:  # migrate-legacy opens the warehouse by explicit path
        assert explicit.counts()["jobs"] == 0
    assert (data_dir / "jobs.db").exists()  # the legacy file is never touched by the store


def test_reopening_the_warehouse_is_a_no_op(store):
    store.close()
    JobStore(store.path).close()
    JobStore(store.path).close()


def test_insert_then_find_round_trips_the_contract(store):
    store.insert_job(posting(salary_text="£70k"), Assessment(72, "ok", 70000.0, 70000.0), _now())
    found = store.find_job(("adzuna", "1"))
    assert found.status == "shortlist"
    assert found.score == 72
    assert found.salary_text == "£70k"


def test_picks_and_outcomes_round_trip(store):
    store.insert_job(posting(), Assessment(72, "ok"), _now())
    row = job()
    store.insert_picks([Pick(theta=0.5, job=row, pool="best_match", arm="engineer|senior|board")], "2026-05-10")
    assert store.application_keys() == {("adzuna", "1")}
    store.mark_applied(("adzuna", "1"), "2026-05-10")
    store.set_outcome(("adzuna", "1"), "success", "2026-05-12")
    assert store.outcomes_by_arm() == [("engineer|senior|board", "success")]


def test_replies_store_named_columns_and_skip_non_job_mail_on_load(store):
    store.save_reply(Reply("m1", "2026-05-04T10:00:00", "hr@acme.co.uk", "Interview", "interview", attachments=["/x.ics"]))
    store.save_reply(Reply("m2", "2026-05-04T11:00:00", "news@example.com", "Digest", "not_job"))
    assert store.has_reply("m1") and not store.has_reply("m3")
    loaded = store.load_replies()
    assert [r.msg_id for r in loaded] == ["m1"]
    assert loaded[0].attachments == ["/x.ics"]


def _now():
    from tests.conftest import NOW

    return NOW
