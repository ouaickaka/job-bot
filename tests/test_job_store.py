"""Resource tests: the job store. Real sqlite in tmp_path. Covers migration, named-column writes and round trips."""

import sqlite3

from jobbot.contracts import Assessment, Pick, Reply
from jobbot.resource_access.job_store import JobStore
from tests.conftest import job, posting


def test_a_legacy_database_is_migrated_in_place_and_keeps_its_rows(tmp_path):
    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(path)
    legacy.execute("create table jobs(source text, ext_id text, title text, status text, score int, primary key(source, ext_id))")
    legacy.execute("insert into jobs values('adzuna','7','AI Engineer','shortlist',66)")
    legacy.commit()
    legacy.close()

    store = JobStore(path)
    found = store.find_job(("adzuna", "7"))
    assert found is not None and found.title == "AI Engineer" and found.score == 66
    columns = {row["name"] for row in store._conn.execute("pragma table_info(jobs)")}
    assert {"jev_location", "ats_at", "spec_text"} <= columns
    store.close()
    JobStore(path).close()  # a second migration is a no-op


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
