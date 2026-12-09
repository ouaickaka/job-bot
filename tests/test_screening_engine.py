"""Engine tests: Jev screening policy. Pure, offline."""

import pytest

from jobbot.engines import screening_engine as se
from jobbot.utilities import config
from tests.conftest import job


def answers(location=1.0, red_flag=0.0, seniority="senior", fit=3.0):
    return {
        "location_ok": {"noul": location},
        "seniority": {"choice": seniority},
        "fit": {"score": fit},
        "red_flag": {"noul": red_flag},
    }


def test_a_strong_fit_scores_and_shortlists():
    screening = se.combine(60, answers())
    assert screening.final_score == 110  # 60 + 30 (fit) + 15 (location) + 5 (senior)
    assert screening.status == "shortlist"


@pytest.mark.parametrize(
    ("kwargs", "status"),
    [
        ({"location": 0.2}, "filtered:jev_location"),
        ({"red_flag": 0.9}, "filtered:jev_redflag"),
        ({"seniority": "junior"}, "filtered:jev_junior"),
        ({"fit": 0.5}, "filtered:jev_poor_fit"),
    ],
)
def test_each_rule_filters_in_order(kwargs, status):
    assert se.combine(60, answers(**kwargs)).status == status


def test_state_carries_profile_and_spec_and_is_truncated():
    row = job(description="x" * 6000, spec_text="Spec line")
    state = se.build_state(row, row.description)
    assert state["candidate"] == config.PROFILE
    assert "Job specification:\nSpec line" in state["advert"]
    assert len(state["advert"]) == se.STATE_ADVERT_LIMIT


def test_screened_report_keeps_the_first_row_per_role():
    rows = [job(ext_id="1", title="AI Engineer"), job(ext_id="2", title="ai  engineer!")]
    assert [r.ext_id for r in se.dedupe_screened(rows)] == ["1"]
