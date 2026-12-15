"""Engine tests: Thompson sampling selection. Pure, offline."""

import pytest

from jobbot.engines import selection_engine as se
from tests.conftest import job


@pytest.mark.parametrize(
    ("title", "family"),
    [("Head of AI", "head_of"), ("Forward Deployed Engineer", "forward_deployed"), ("Lead AI Engineer", "lead_engineer"),
     ("Senior AI Engineer", "engineer"), ("Data Scientist", "other")],
)  # fmt: skip
def test_role_family(title, family):
    assert se.family(title) == family


@pytest.mark.parametrize(
    ("apply_type", "channel"),
    [("linkedin_easy_apply", "linkedin"), ("greenhouse", "company_ats"), ("external", "board")],
)
def test_channel(apply_type, channel):
    assert se.channel(apply_type) == channel


def test_an_unknown_seniority_is_its_own_arm_value():
    assert se.arm_of(job(title="Senior AI Engineer", jev_seniority=None, apply_type="external")) == "engineer|unknown|board"


@pytest.mark.parametrize(
    ("changes", "passes"),
    [
        ({}, True),
        ({"jev_location": None}, False),  # unscreened
        ({"jev_location": 0.2}, False),
        ({"jev_redflag": 0.9}, False),
        ({"jev_seniority": "junior"}, False),
    ],
)
def test_hard_rules_are_never_explored(changes, passes):
    assert se.passes_hard_rules(job(**changes)) is passes


def test_applied_jobs_are_never_candidates():
    applied_key = ("adzuna", "1")
    jobs = [job(ats_score_tailored=90), job(ext_id="2", status="applied: acme", ats_score_tailored=90)]
    exploit, explore = se.eligible(jobs, {applied_key})
    assert exploit == [] and explore == []


def test_draws_are_deterministic_for_a_given_day():
    candidates = [job(ext_id=str(i), title=f"Senior AI Engineer {i}", company=f"Co{i}", ats_score_tailored=90) for i in range(6)]
    first = se.draw(candidates, [], {}, "2026-05-10")
    second = se.draw(candidates, [], {}, "2026-05-10")
    assert [p.job.ext_id for p in first] == [p.job.ext_id for p in second]
    assert len(first) == min(len(candidates), se.DAILY_TOTAL)


def test_the_same_role_is_picked_once():
    twins = [job(ext_id="1", ats_score_tailored=90), job(ext_id="2", source="reed", ats_score_tailored=90)]
    picks = se.draw(twins, [], {}, "2026-05-10")
    assert len(picks) == 1


def test_arm_stats_count_successes_and_failures():
    assert se.arm_stats([("a", "success"), ("a", "failure"), ("a", "success"), ("b", "failure")]) == {"a": (2, 1), "b": (0, 1)}


def test_learning_rows_order_by_posterior_mean():
    rows = se.learning_rows({"engine|senior|board": (3, 1)}, {"engine|senior|board", "other|unknown|board"})
    assert rows[0].arm == "engine|senior|board"
    assert round(rows[0].posterior, 4) == round(4 / 24, 4)
    assert rows[1].posterior == pytest.approx(1 / 20)
