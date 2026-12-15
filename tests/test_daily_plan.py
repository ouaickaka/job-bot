"""One pick set per day: rerunning `pick` returns the existing plan. Offline, on a temporary warehouse."""

from pathlib import Path

from jobbot.contracts import Assessment, Match, Screening
from jobbot.engines import selection_engine
from jobbot.managers import search_manager
from jobbot.resource_access.job_store import JobStore
from tests.conftest import NOW, posting

DAY = "2026-05-10"


def add_candidate(store: JobStore, index: int) -> None:
    """A shortlisted, screened job whose tailored match is at least 70, so it is a best-match candidate."""
    row = posting(ext_id=f"c{index}", title=f"Senior AI Engineer {index}", company=f"Company {index}", location="Remote UK")
    store.insert_job(row, Assessment(score=70, reason="ok"), NOW)
    store.save_screening(
        row.key, Screening(location_ok=0.9, seniority="senior", fit=3.0, red_flag=0.1, final_score=110, status="shortlist")
    )
    store.save_match(row.key, Match(base_score=60, tailored_score=80, added_terms=[], gaps=[], required=[], nice=[], pdf_path=None))


def test_a_rerun_returns_the_day_plan_and_adds_no_picks(store: JobStore, data_dir: Path, monkeypatch):
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 5)
    for index in range(7):
        add_candidate(store, index)
    first = search_manager.pick(DAY, store=store)
    assert len(first) == 5

    for index in range(7, 10):  # a later search adds candidates; they must not change today's plan
        add_candidate(store, index)
    second = search_manager.pick(DAY, store=store)

    assert [p.job.key for p in second] == [p.job.key for p in first]
    assert len(store.planned_picks(DAY)) == 5
    assert "5 picked by" in (data_dir / "today.md").read_text()


def test_an_empty_plan_is_a_plan_too(store: JobStore):
    assert search_manager.pick(DAY, store=store) == []
    add_candidate(store, 0)
    assert search_manager.pick(DAY, store=store) == []  # the day's plan exists (empty); a rerun adds nothing
    assert store.planned_picks(DAY) == []


def test_another_day_gets_its_own_plan(store: JobStore):
    for index in range(2):
        add_candidate(store, index)
    assert len(search_manager.pick(DAY, store=store)) == 2
    add_candidate(store, 2)
    next_day = search_manager.pick("2026-05-11", store=store)
    assert [p.job.ext_id for p in next_day] == ["c2"]  # the two picked on the first day are no longer candidates
