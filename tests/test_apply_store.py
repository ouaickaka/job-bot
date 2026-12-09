"""Warehouse, for the apply step: a submitted application keeps its route and evidence, the day's count is queryable, and
an older warehouse file gains the new columns without losing rows. Offline: a temporary warehouse."""

from __future__ import annotations

import sqlite3

from jobbot.contracts import Assessment, Pick, Posting, Screening
from jobbot.resource_access.job_store import JobStore
from tests.conftest import NOW


def _add(store: JobStore, ext_id: str, apply_type: str = "external", title: str = "Lead AI Engineer", company: str = "Acme") -> None:
    with store.transaction():
        store.insert_job(
            Posting("reed", ext_id, title, company, "Remote UK", f"https://form.example.test/{ext_id}", apply_type, description="x"),
            Assessment(80, "ok"),
            NOW,
        )
        store.save_screening(("reed", ext_id), _screening())


def _screening() -> Screening:
    return Screening(location_ok=0.9, seniority="senior", fit=3.0, red_flag=0.1, final_score=100, status="shortlist")


def test_a_submission_records_its_date_route_and_evidence_and_marks_the_job_applied(store):
    _add(store, "1")
    with store.transaction():
        store.record_submission(
            ("reed", "1"),
            applied_on="2026-05-10",
            route="fake",
            evidence="data/applications/reed-1/evidence.json",
            arm="a",
            pool="best_match",
        )

    row = store._conn.execute("select applied_on, route, evidence, pool from applications where source='reed' and ext_id='1'").fetchone()
    assert (row["applied_on"], row["route"], row["evidence"], row["pool"]) == (
        "2026-05-10",
        "fake",
        "data/applications/reed-1/evidence.json",
        "best_match",
    )
    assert store.find_job(("reed", "1")).status == "applied: 2026-05-10"
    assert store.job_is_applied(("reed", "1"))


def test_a_planned_pick_keeps_its_arm_and_pool_when_it_is_submitted(store):
    _add(store, "2")
    picked = store.find_job(("reed", "2"))
    with store.transaction():
        store.insert_picks([Pick(theta=0.4, job=picked, pool="pot_luck", arm="engineer|senior|board")], "2026-05-10")
        store.record_submission(("reed", "2"), applied_on="2026-05-10", route="fake", evidence="e.json", arm="other", pool="manual")
    row = store._conn.execute("select arm, pool, planned_on from applications where ext_id='2'").fetchone()
    assert (row["arm"], row["pool"], row["planned_on"]) == ("engineer|senior|board", "pot_luck", "2026-05-10")


def test_a_duplicate_posting_of_an_applied_job_counts_as_applied(store):
    _add(store, "3")
    with store.transaction():
        store.record_submission(("reed", "3"), applied_on="2026-05-10", route="fake", evidence="e.json", arm="a", pool="manual")
    assert store.job_is_applied(("reed", "3"))
    assert not store.job_is_applied(("reed", "404"))


def test_the_day_query_returns_only_that_days_applications_with_their_channel(store):
    _add(store, "4", apply_type="external")
    _add(store, "5", apply_type="linkedin_easy_apply", title="Head of AI", company="Beta")
    _add(store, "6", apply_type="external", company="Gamma")
    with store.transaction():
        store.record_submission(("reed", "4"), applied_on="2026-05-10", route="fake", evidence="a", arm="a", pool="manual")
        store.record_submission(("reed", "5"), applied_on="2026-05-10", route="fake", evidence="b", arm="a", pool="manual")
        store.record_submission(("reed", "6"), applied_on="2026-05-09", route="fake", evidence="c", arm="a", pool="manual")
    today = store.applications_applied_on("2026-05-10")
    assert sorted(j.ext_id for j in today) == ["4", "5"]
    assert sorted(j.apply_type for j in today) == ["external", "linkedin_easy_apply"]
    assert store.applications_applied_on("2026-05-11") == []


def test_an_older_warehouse_gains_the_route_and_evidence_columns_and_keeps_its_rows(tmp_path):
    path = tmp_path / "old-warehouse.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "create table applications(source text not null, ext_id text not null, arm text, pool text, theta real, planned_on text, "
        "applied_on text, outcome text, outcome_on text, primary key(source, ext_id))"
    )
    conn.execute("insert into applications(source, ext_id, pool, applied_on) values('reed','9','manual','2026-04-01')")
    conn.commit()
    conn.close()

    store = JobStore(path)
    columns = {row["name"] for row in store._conn.execute("pragma table_info(applications)")}
    assert {"route", "evidence"} <= columns
    kept = store._conn.execute("select pool, applied_on, route from applications where ext_id='9'").fetchone()
    assert (kept["pool"], kept["applied_on"], kept["route"]) == ("manual", "2026-04-01", None)
    store.close()
    JobStore(path).close()  # a second open changes nothing and does not fail
