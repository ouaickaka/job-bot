"""Apply engine: how a form is answered and when a submit may go ahead. Pure functions, offline, the real config bank."""

from __future__ import annotations

import pytest

from jobbot.contracts import Answer, ApplicationRun, FormQuestion
from jobbot.engines import application_engine as engine
from jobbot.utilities import config
from tests.conftest import job

BANK = {"profile": config.PROFILE_FIELDS, "answers": config.ANSWERS}
EVIDENCE = "Led a team of 4 and shipped production LLM agents in Python."


def q(qid: str, label: str, kind: str = "text", options: list[str] | None = None, required: bool = False) -> FormQuestion:
    return FormQuestion(qid, label, kind, list(options or []), required)


def resolve_one(question: FormQuestion, cv_path: str | None = None):
    answers, unresolved, needs_jev, needs_writer = engine.resolve([question], job(), EVIDENCE, BANK, cv_path=cv_path)
    return (answers[0] if answers else None), bool(unresolved), bool(needs_jev), bool(needs_writer)


def value_of(question: FormQuestion, cv_path: str | None = None) -> str:
    answer, unresolved, needs_jev, needs_writer = resolve_one(question, cv_path)
    assert answer is not None, (
        f"expected an answer for {question.label!r} (unresolved={unresolved}, jev={needs_jev}, writer={needs_writer})"
    )
    return answer.value


def test_contact_details_come_from_the_profile():
    assert value_of(q("a", "First name")) == "Kaka"
    assert value_of(q("b", "Last name")) == "Patel"
    assert value_of(q("c", "Email *")) == "ouaickaka@icloud.com"
    assert value_of(q("d", "Mobile phone number")) == "07739049134"
    assert value_of(q("e", "LinkedIn profile")) == "https://linkedin.com/in/kakapatel"
    assert value_of(q("f", "Current location")) == "Wolverhampton, UK"
    assert value_of(q("g", "Full name")) == "Kaka Patel"


def test_a_name_field_about_something_else_is_not_the_candidate_name():
    answer, unresolved, _, _ = resolve_one(q("u", "Name of your university"))
    assert answer is None and unresolved


def test_right_to_work_and_sponsorship_are_the_bank_answers_on_yes_no_questions():
    assert value_of(q("rtw", "Do you have the right to work in the UK?", "radio", ["Yes", "No"], True)) == "Yes"
    assert value_of(q("spo", "Will you now or in the future require sponsorship?", "select", ["Yes", "No"])) == "No"


def test_a_yes_with_a_reason_after_it_is_still_the_bank_yes():
    assert value_of(q("trv", "Are you willing to travel?", "radio", ["Yes, I am happy to travel", "No"])) == "Yes, I am happy to travel"


def test_relocation_and_travel_follow_the_bank():
    assert value_of(q("rel", "Are you willing to relocate?", "radio", ["Yes", "No"])) == "No"
    assert value_of(q("trv", "Are you willing to travel for work?", "radio", ["Yes", "No"])) == "Yes"


def test_a_yes_no_bank_rule_on_a_free_text_box_is_not_guessed():
    answer, unresolved, needs_jev, needs_writer = resolve_one(q("rtw", "Do you have the right to work in the UK?", "text"))
    assert answer is None and unresolved and not needs_jev and not needs_writer


def test_notice_period_is_six_months_when_the_form_offers_it():
    assert value_of(q("n1", "Notice period")) == "6 months"
    assert value_of(q("n2", "Notice period", "select", ["1 month", "3 months", "6 months"])) == "6 months"


def test_a_notice_list_without_six_months_goes_to_jev_instead_of_a_guess():
    _, unresolved, needs_jev, _ = resolve_one(q("n3", "Notice period", "select", ["1 month", "3 months"]))
    assert not unresolved and needs_jev


def test_salary_is_the_bank_figure_and_a_day_rate_is_left_for_a_person():
    assert value_of(q("s1", "Expected annual salary (GBP)", "number")) == "85000"
    _, unresolved, _, _ = resolve_one(q("s2", "Expected day rate", "number"))
    assert unresolved
    _, unresolved, _, _ = resolve_one(q("s3", "Salary expectation per hour", "text"))
    assert unresolved


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("How many years of experience do you have with AI / LLM agents?", "2"),
        ("Years of experience with Python", "2"),
        ("Years of experience with TypeScript or React", "2"),
        ("Years of experience with Claude Code", str(config.ANSWERS["years"]["claude_code"])),
        ("Years of leadership or management experience", "1"),
        ("Years of experience with AWS, Docker or Terraform", "1"),
        ("Years of experience with Kubernetes", "0"),
        ("Years of experience with Azure", "0"),
        ("Years of experience with AI and Kubernetes", "0"),
        ("Years of experience with ML model training", "0"),
    ],
)
def test_years_of_experience_follow_the_topic_bank(label, expected):
    assert value_of(q("y", label, "number")) == expected


def test_claude_code_years_never_exceed_the_two_year_ceiling():
    assert int(config.ANSWERS["years"]["claude_code"]) <= 2


def test_a_years_question_on_a_topic_the_bank_does_not_name_is_left_for_a_person():
    answer, unresolved, needs_jev, needs_writer = resolve_one(q("y", "Years of experience with Rust", "number", required=True))
    assert answer is None and unresolved and not needs_jev and not needs_writer


def test_a_years_choice_is_matched_to_its_option_exactly():
    assert value_of(q("y", "Years of experience with Python", "select", ["0", "1", "2", "3+"])) == "2"
    _, unresolved, needs_jev, _ = resolve_one(q("y2", "Years of experience with Python", "select", ["Under 1 year", "2 years"]))
    assert not unresolved and needs_jev


def test_equal_opportunity_questions_take_prefer_not_to_say_when_offered():
    answer, _, _, _ = resolve_one(q("g", "Gender", "select", ["Male", "Female", "Prefer not to say"]))
    assert answer == Answer("g", "Prefer not to say", "default", 1.0)
    answer, _, _, _ = resolve_one(q("d", "Do you have a disability?", "radio", ["Yes", "No", "I prefer not to say"]))
    assert answer.value == "I prefer not to say"


def test_equal_opportunity_questions_without_that_option_stay_unresolved():
    answer, unresolved, needs_jev, _ = resolve_one(q("e", "Ethnicity", "select", ["White", "Asian"], required=True))
    assert answer is None and unresolved and not needs_jev
    answer, unresolved, _, _ = resolve_one(q("g2", "Gender", "text"))
    assert answer is None and unresolved


def test_the_cv_goes_to_the_file_question_and_other_documents_do_not():
    answer, _, _, _ = resolve_one(q("cv", "Upload your CV", "file"), cv_path="/data/cvs/acme.pdf")
    assert answer == Answer("cv", "/data/cvs/acme.pdf", "cv", 1.0)
    answer, unresolved, _, _ = resolve_one(q("cl", "Upload a cover letter", "file"), cv_path="/data/cvs/acme.pdf")
    assert answer is None and unresolved
    answer, unresolved, _, _ = resolve_one(q("cv2", "CV", "file"), cv_path=None)
    assert answer is None and unresolved


def test_a_choice_the_bank_does_not_cover_goes_to_jev():
    _, unresolved, needs_jev, _ = resolve_one(q("h", "How did you hear about us?", "select", ["LinkedIn", "Referral", "Other"]))
    assert not unresolved and needs_jev


def test_a_checkbox_is_never_ticked_by_the_bot():
    answer, unresolved, needs_jev, needs_writer = resolve_one(q("c", "I agree to the privacy notice", "checkbox", ["Agree"], True))
    assert answer is None and unresolved and not needs_jev and not needs_writer


def test_open_questions_go_to_the_writer_and_short_fields_do_not():
    assert resolve_one(q("t", "Tell us about a project you shipped", "textarea"))[3]
    assert resolve_one(q("w", "Why do you want to work here?", "text"))[3]
    answer, unresolved, _, needs_writer = resolve_one(q("jt", "Current job title", "text"))
    assert answer is None and unresolved and not needs_writer


def test_a_required_question_nobody_can_answer_stays_unresolved_and_needs_review():
    answers, unresolved, needs_jev, needs_writer = engine.resolve(
        [q("clr", "Security clearance number", "text", required=True)], job(), EVIDENCE, BANK
    )
    assert answers == [] and [question.id for question in unresolved] == ["clr"]
    assert needs_jev == [] and needs_writer == []
    assert engine.status_for(unresolved) == "needs_review"


def test_optional_gaps_leave_the_run_filled():
    assert engine.status_for([]) == "filled"
    assert engine.status_for([q("o", "Anything else?", "text")]) == "filled"


def test_free_text_gaps_do_not_block_a_route_check():
    gaps = [q("t", "Describe a project", "textarea", required=True), q("s", "Security clearance", "text", required=True)]
    assert [question.id for question in engine.blocking(gaps)] == ["s"]


def test_a_jev_choice_is_accepted_only_at_the_floor_and_only_from_the_options():
    question = q("h", "How did you hear about us?", "select", ["LinkedIn", "Referral", "Other"])
    accepted = engine.accept_choice(question, {"choice": {"choice": "Referral", "confidence": 0.95}})
    assert accepted == Answer("h", "Referral", "jev", 0.95)
    assert engine.accept_choice(question, {"choice": {"choice": "referral", "confidence": 0.9}}).value == "Referral"
    assert engine.accept_choice(question, {"choice": {"choice": "Referral", "confidence": 0.89}}) is None
    assert engine.accept_choice(question, {"choice": {"choice": "Podcast", "confidence": 0.99}}) is None
    assert engine.accept_choice(question, {}) is None


def test_the_jev_choice_request_lists_the_options_and_the_evidence():
    question = q("h", "How did you hear about us?", "select", ["LinkedIn", "Referral"])
    questions, state = engine.choice_request(question, job(), EVIDENCE)
    assert questions["choice"]["criteria"] == {"LinkedIn": "LinkedIn", "Referral": "Referral"}
    assert state["evidence"] == EVIDENCE and state["question"] == "How did you hear about us?"


def test_the_writer_answer_is_read_from_the_answer_tags_only():
    text = "<evidence_note>Led a team of 4.</evidence_note>\n<answer>I led a team of four.</answer>"
    assert engine.parse_answer(text) == "I led a team of four."
    assert engine.parse_answer("<answer>Cut off at the end") == "Cut off at the end"
    assert engine.parse_answer("<answer>   </answer>") is None
    assert engine.parse_answer("no tags at all") is None


def test_the_writer_prompt_is_the_answer_prompt_with_the_advert_as_data():
    prompt = engine.writer_prompt(q("t", "Tell us about a project", "textarea"), job(description="Python and LLMs."), EVIDENCE)
    assert "<evidence" in prompt and "<job_advert" in prompt and "<instructions>" in prompt
    assert "Python and LLMs." in prompt


def test_the_writer_answer_needs_a_fact_check_at_the_floor():
    assert engine.accept_fact_check({"supported": {"noul": 0.9}}) == 0.9
    assert engine.accept_fact_check({"supported": {"noul": 0.89}}) is None
    assert engine.accept_fact_check({}) is None


def test_the_fact_check_request_carries_the_answer_and_the_evidence():
    questions, state = engine.fact_check_request("I led a team of four.", EVIDENCE)
    assert "supported" in questions and questions["supported"]["type"] == "noul"
    assert state == {"evidence": EVIDENCE, "answer": "I led a team of four."}


def _run(value: str = "Yes", cv: str = "/x.pdf", unresolved: list[FormQuestion] | None = None) -> ApplicationRun:
    return ApplicationRun(
        ("reed", "1"), "fake", "filled", answers=[Answer("a", value, "bank", 1.0)], cv_path=cv, unresolved=list(unresolved or [])
    )


def test_a_run_fingerprint_changes_with_the_answers_the_cv_or_the_blanks():
    assert engine.fingerprint(_run()) == engine.fingerprint(_run())
    assert engine.fingerprint(_run()) != engine.fingerprint(_run(value="No"))
    assert engine.fingerprint(_run()) != engine.fingerprint(_run(cv="/y.pdf"))
    assert engine.fingerprint(_run()) != engine.fingerprint(_run(unresolved=[q("b", "Extra")]))


def test_the_run_record_keeps_every_question_and_the_source_of_each_answer():
    run = ApplicationRun(
        ("reed", "1"),
        "fake",
        "needs_review",
        questions=[q("a", "First name")],
        answers=[Answer("a", "Kaka", "bank", 1.0)],
        unresolved=[q("b", "Security clearance", required=True)],
    )
    record = engine.record(run, job(title="Lead AI Engineer", company="Acme"), mode="dry_run", at="2026-05-10T09:00:00")
    assert record["job"] == "reed:1" and record["title"] == "Lead AI Engineer" and record["mode"] == "dry_run"
    assert record["answers"] == [{"question_id": "a", "value": "Kaka", "source": "bank", "confidence": 1.0}]
    assert record["unresolved"][0]["required"] is True
    assert record["questions"][0]["label"] == "First name"
    assert record["fingerprint"] == engine.fingerprint(run)


def test_the_submit_gate_refuses_in_a_fixed_order_and_names_the_reason():
    posting = job(apply_type="external")
    base = dict(applied_today=[], already_applied=False, in_progress=False, stopped=False, daily_total=5, linkedin_daily=8)
    assert engine.refusal(posting, **base) is None
    assert "kill switch" in engine.refusal(posting, **{**base, "stopped": True})
    assert "already has an application" in engine.refusal(posting, **{**base, "already_applied": True})
    assert "started" in engine.refusal(posting, **{**base, "in_progress": True})
    full = [job(source="reed", ext_id=str(n), apply_type="external") for n in range(5)]
    assert "daily cap reached: 5 of 5" in engine.refusal(posting, **{**base, "applied_today": full})
    assert "kill switch" in engine.refusal(posting, **{**base, "applied_today": full, "stopped": True})  # the kill switch comes first


def test_the_linkedin_cap_counts_only_linkedin_applications_and_only_blocks_linkedin():
    eight = [job(source="linkedin", ext_id=str(n), apply_type="linkedin_easy_apply") for n in range(8)]
    base = dict(already_applied=False, in_progress=False, stopped=False, daily_total=20, linkedin_daily=8)
    assert "LinkedIn daily cap reached: 8 of 8" in engine.refusal(job(apply_type="linkedin_easy_apply"), applied_today=eight, **base)
    assert engine.refusal(job(apply_type="external"), applied_today=eight, **base) is None
    assert engine.refusal(job(apply_type="linkedin_easy_apply"), applied_today=eight[:7], **base) is None
