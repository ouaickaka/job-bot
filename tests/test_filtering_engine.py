"""Engine tests: filtering and scoring rules. Pure, offline."""

import pytest

from jobbot.contracts import Assessment, StoredJob
from jobbot.engines import filtering_engine as fe
from tests.conftest import job, posting


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("£60,000 - £75,000", (60000.0, 75000.0)),
        ("£65k", (65000.0, 65000.0)),
        ("100k GBP", (100000.0, 100000.0)),
        ("£400/day", (88000.0, 88000.0)),
        ("£5,000", (None, None)),
        ("", (None, None)),
    ],
)
def test_money_reads_annual_gbp(text, expected):
    assert fe.money(text) == expected


def test_title_outside_the_search_is_rejected():
    assert fe.assess(posting(title="Accountant")) == Assessment(None, "title")


def test_excluded_title_words_are_rejected():
    assert fe.assess(posting(title="Junior AI Engineer")).reason == "excluded title"


def test_board_job_outside_the_uk_is_rejected():
    verdict = fe.assess(posting(source="greenhouse", location="New York, NY"))
    assert verdict == Assessment(None, "not UK")


def test_out_of_area_linkedin_job_is_rejected():
    assert fe.assess(posting(source="linkedin", location="Leeds")).reason == "location"


def test_city_only_aggregator_job_is_kept_with_a_location_penalty():
    verdict = fe.assess(posting(location="Paris, France"))
    assert verdict.score == 40  # 50 base, minus 10 for the unknown working pattern
    assert verdict.needs_location_check is True


def test_salary_ceiling_below_the_floor_is_rejected():
    assert fe.assess(posting(salary_min=30000, salary_max=40000)).reason == "salary"


def test_remote_senior_role_scores_as_documented():
    verdict = fe.assess(posting(title="Senior AI Engineer", location="Remote (UK)"))
    assert verdict.score == 72  # 50 base + 12 senior + 10 remote
    assert verdict.status == "shortlist"


def test_filtered_assessment_has_a_filtered_status():
    assert Assessment(None, "salary").status == "filtered:salary"


def test_rescore_is_allowed_only_for_unscreened_unapplied_jobs():
    assert fe.may_rescore(job(screened=False, status="shortlist"))
    assert not fe.may_rescore(job(screened=True, status="shortlist"))
    assert not fe.may_rescore(job(screened=False, status="applied: acme"))


def test_dedupe_keeps_the_best_score_per_role():
    first = (60, posting(source="reed", ext_id="a"), Assessment(60, "ok"))
    better = (75, posting(source="linkedin", ext_id="b"), Assessment(75, "ok"))
    other = (50, posting(title="Head of AI", ext_id="c"), Assessment(50, "ok"))
    ranked = fe.dedupe_roles([first, better, other])
    assert [score for score, _, _ in ranked] == [75, 50]


def test_stored_job_type_is_the_contract():
    assert isinstance(job(), StoredJob)
