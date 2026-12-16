"""Apply manager: dry runs, gated submits, the recorded evidence, check_routes and login. Offline: FakeRoute, a fake model,
a fixed clock and a recorded sleep. Each test uses a temporary warehouse and data folder (conftest)."""

from __future__ import annotations

import json

import pytest

from jobbot.contracts import Answer, FormQuestion, JobBotError
from jobbot.engines import application_engine, selection_engine
from jobbot.managers import apply_manager
from jobbot.resource_access import application_access, raw_store
from jobbot.utilities import config
from tests.apply_support import CLOCK, FORM, TODAY, FakeModel, add_job, plan, routes, run_dry, run_submit
from tests.fakes import FakeRoute


@pytest.fixture
def cv(tmp_path, monkeypatch):
    """A base CV that exists, so file questions can be answered. Without it the real ~/Documents CV would be read."""
    path = tmp_path / "base-cv.pdf"
    path.write_bytes(b"%PDF base")
    monkeypatch.setattr(config, "BASE_CV_PDF", path)
    return path


@pytest.fixture
def sleeps():
    return []  # the pauses the manager asked for, in seconds


# --- dry runs -------------------------------------------------------------------------------------------


def test_a_dry_run_fills_the_form_saves_a_screenshot_and_never_submits(store, monkeypatch, cv):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    add_job(store, "1")

    (run,) = run_dry(store, FakeModel(), ("reed", "1"))

    assert run.status == "filled" and run.route == "fake"
    assert fake.submitted == 0 and "submit" not in fake.calls
    assert [a.question_id for a in run.answers] == ["first", "email", "rtw", "spon"]
    assert {a.question_id: a.source for a in run.answers} == {"first": "bank", "email": "bank", "rtw": "bank", "spon": "bank"}
    assert fake.calls[:3] == ["open", "read_questions", "fill"] and fake.calls[-1] == "close"
    shot = config.applications_dir() / "reed-1" / "form.png"
    assert shot.exists() and run.screenshots == [str(shot)]


def test_a_dry_run_writes_the_run_record_and_the_bronze_copy(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute(questions=FORM))
    add_job(store, "2")
    run_dry(store, FakeModel(), ("reed", "2"))

    record = json.loads((config.applications_dir() / "reed-2" / "run.json").read_text())
    assert record["mode"] == "dry_run" and record["status"] == "filled" and record["job"] == "reed:2"
    assert {a["question_id"] for a in record["answers"]} >= {"rtw", "spon"}
    assert record["questions"][0]["label"] == "First name" and record["fingerprint"]
    assert [row.kind for row in raw_store.records("application")] == ["application"]


def test_a_dry_run_with_no_names_uses_todays_picks(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute(questions=FORM))
    plan(store, add_job(store, "3"))
    runs = apply_manager.dry_run(store=store, decisions=FakeModel(), clock=CLOCK)
    assert [r.job_key for r in runs] == [("reed", "3")]


def test_no_plan_for_today_is_a_clear_error_not_an_empty_run(store, monkeypatch):
    routes(monkeypatch, FakeRoute(questions=FORM))
    with pytest.raises(JobBotError, match="jobbot pick"):
        apply_manager.dry_run(store=store, decisions=FakeModel(), clock=CLOCK)


def test_a_job_no_route_accepts_is_manual_and_no_browser_is_opened(store, monkeypatch, cv):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    add_job(store, "4", host="jobs.elsewhere.test")
    (run,) = run_dry(store, FakeModel(), ("reed", "4"))
    assert run.status == "manual" and "apply by hand" in run.error
    assert fake.calls == []


def test_an_unknown_required_question_is_needs_review_and_is_never_submitted(store, monkeypatch, cv):
    fake = routes(monkeypatch, FakeRoute(questions=[*FORM, FormQuestion("clr", "Security clearance number", "text", [], True)]))[0]
    add_job(store, "5")
    model = FakeModel()

    (dry,) = run_dry(store, model, ("reed", "5"))
    assert dry.status == "needs_review" and [q.id for q in dry.unresolved] == ["clr"]

    (sent,) = run_submit(store, model, [], ("reed", "5"))
    assert sent.status == "needs_review" and fake.submitted == 0


def test_a_failing_model_call_leaves_the_question_blank_and_the_run_goes_on(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute(questions=[FormQuestion("h", "How did you hear about us?", "select", ["LinkedIn", "Referral"], False)]))
    add_job(store, "6")
    (run,) = run_dry(store, FakeModel(fail=True), ("reed", "6"))
    assert run.status == "filled" and [q.id for q in run.unresolved] == ["h"]


def test_a_jev_choice_below_the_floor_is_not_used(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute(questions=[FormQuestion("h", "How did you hear about us?", "select", ["LinkedIn", "Referral"], True)]))
    add_job(store, "7")
    (run,) = run_dry(store, FakeModel(confidence=0.85), ("reed", "7"))
    assert run.answers == [] and [q.id for q in run.unresolved] == ["h"] and run.status == "needs_review"


def test_a_jev_choice_at_the_floor_is_used_and_recorded_with_its_source(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute(questions=[FormQuestion("h", "How did you hear about us?", "select", ["LinkedIn", "Referral"], True)]))
    add_job(store, "8")
    (run,) = run_dry(store, FakeModel(choice="Referral", confidence=0.9), ("reed", "8"))
    assert [(a.question_id, a.value, a.source) for a in run.answers] == [("h", "Referral", "jev")]


def test_a_writer_answer_is_used_only_after_the_fact_check_passes(store, monkeypatch, cv):
    question = FormQuestion("t", "Tell us about a project you shipped", "textarea", [], True)
    routes(monkeypatch, FakeRoute(questions=[question]))
    add_job(store, "9")
    (good,) = run_dry(store, FakeModel(fact=0.95), ("reed", "9"))
    assert good.answers[0].source == "writer" and good.answers[0].value == "I led a team of four."
    (bad,) = run_dry(store, FakeModel(fact=0.6), ("reed", "9"))
    assert bad.answers == [] and bad.status == "needs_review"


def test_the_cv_is_the_tailored_pdf_when_there_is_one_and_the_base_otherwise(store, monkeypatch, cv, tmp_path):
    routes(monkeypatch, FakeRoute(questions=[FormQuestion("cv", "Upload your CV", "file", [], True)]))
    tailored = tmp_path / "acme.pdf"
    tailored.write_bytes(b"%PDF tailored")
    add_job(store, "10", tailored=tailored)
    add_job(store, "11")
    (first, second) = run_dry(store, FakeModel(), ("reed", "10"), ("reed", "11"))
    assert first.cv_path == str(tailored) and second.cv_path == str(cv)


def test_a_file_question_without_any_cv_is_left_for_a_person(store, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BASE_CV_PDF", tmp_path / "missing.pdf")
    routes(monkeypatch, FakeRoute(questions=[FormQuestion("cv", "Upload your CV", "file", [], True)]))
    add_job(store, "12")
    (run,) = run_dry(store, FakeModel(), ("reed", "12"))
    assert run.status == "needs_review" and run.cv_path is None


# --- submits ----------------------------------------------------------------------------------------------


def test_a_submit_sends_records_the_evidence_and_marks_the_job_applied(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM, evidence={"reference": "R-42"}))[0]
    add_job(store, "20")

    (run,) = run_submit(store, FakeModel(), sleeps, ("reed", "20"))

    assert run.status == "submitted" and fake.submitted == 1
    evidence_file = config.applications_dir() / "reed-20" / "evidence.json"
    assert json.loads(evidence_file.read_text())["reference"] == "R-42"
    assert run.evidence["file"] == str(evidence_file)
    assert not application_access.submission_in_progress(("reed", "20"))
    assert store.job_is_applied(("reed", "20"))
    assert store.find_job(("reed", "20")).status == f"applied: {TODAY}"
    row = store._conn.execute("select route, evidence, pool from applications where ext_id='20'").fetchone()
    assert (row["route"], row["evidence"], row["pool"]) == ("fake", str(evidence_file), "direct")
    assert json.loads((config.applications_dir() / "reed-20" / "run.json").read_text())["status"] == "submitted"


def test_a_submit_of_a_pick_keeps_the_pick_and_marks_it_applied(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM))
    job = add_job(store, "21")
    plan(store, job)
    (run,) = run_submit(store, FakeModel(), sleeps)
    assert run.status == "submitted"
    assert store._conn.execute("select pool from applications where ext_id='21'").fetchone()["pool"] == "best_match"


def test_a_second_submit_of_the_same_job_is_refused(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    add_job(store, "22")
    run_submit(store, FakeModel(), sleeps, ("reed", "22"))
    (again,) = run_submit(store, FakeModel(), sleeps, ("reed", "22"))
    assert again.status == "failed" and "already has an application" in again.error
    assert fake.submitted == 1


def test_a_submit_that_raises_is_failed_and_its_marker_blocks_a_retry(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM, fail_on="submit"))[0]
    add_job(store, "23")
    (run,) = run_submit(store, FakeModel(), sleeps, ("reed", "23"))
    assert run.status == "failed" and "failed on purpose" in run.error
    assert application_access.submission_in_progress(("reed", "23"))
    assert not store.job_is_applied(("reed", "23"))

    (retry,) = run_submit(store, FakeModel(), sleeps, ("reed", "23"))
    assert retry.status == "failed" and "started" in retry.error
    assert fake.calls.count("submit") == 1  # the retry was refused before the route was opened, so submit() ran once


def test_the_daily_cap_stops_submissions_in_code_before_the_route_is_opened(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 1)
    add_job(store, "30")
    add_job(store, "31")

    first, second = run_submit(store, FakeModel(), sleeps, ("reed", "30"), ("reed", "31"))

    assert first.status == "submitted" and second.status == "failed"
    assert "daily cap reached: 1 of 1" in second.error
    assert fake.submitted == 1 and fake.calls.count("open") == 1


def test_the_linkedin_cap_counts_only_linkedin_and_refuses_the_next_one(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    monkeypatch.setattr(selection_engine, "LINKEDIN_CAP", 1)
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 10)
    add_job(store, "40", apply_type="linkedin_easy_apply")
    add_job(store, "41", apply_type="linkedin_easy_apply")
    add_job(store, "42", apply_type="external")

    runs = run_submit(store, FakeModel(), sleeps, ("reed", "40"), ("reed", "41"), ("reed", "42"))

    assert [r.status for r in runs] == ["submitted", "failed", "submitted"]
    assert "LinkedIn daily cap reached: 1 of 1" in runs[1].error
    assert fake.submitted == 2


def test_the_kill_switch_stops_submits_but_not_dry_runs(store, monkeypatch, cv, sleeps, data_dir):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    add_job(store, "50")
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "STOP").write_text("")

    (sent,) = run_submit(store, FakeModel(), sleeps, ("reed", "50"))
    assert sent.status == "failed" and "kill switch" in sent.error and fake.submitted == 0

    (dry,) = run_dry(store, FakeModel(), ("reed", "50"))
    assert dry.status == "filled"


def test_a_changed_answer_since_the_review_is_not_sent(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    add_job(store, "51")
    (reviewed,) = run_dry(store, FakeModel(), ("reed", "51"))

    (stale,) = run_submit(store, FakeModel(), sleeps, ("reed", "51"), expect={("reed", "51"): "not-the-reviewed-fingerprint"})
    assert stale.status == "failed" and "changed since they were reviewed" in stale.error and fake.submitted == 0

    assert reviewed.status == "filled"
    (sent,) = run_submit(
        store, FakeModel(), sleeps, ("reed", "51"), expect={("reed", "51"): apply_manager.review_for(("reed", "51"))["fingerprint"]}
    )
    assert sent.status == "submitted" and fake.submitted == 1


def test_the_reviewed_fingerprint_is_the_one_recorded_for_the_run(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute(questions=FORM))
    add_job(store, "52")
    (run,) = run_dry(store, FakeModel(), ("reed", "52"))
    assert apply_manager.review_for(("reed", "52"))["fingerprint"] == application_engine.fingerprint(run)


def test_submit_waits_a_random_pause_between_applications_only(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM))
    for ext_id in ("60", "61", "62"):
        add_job(store, ext_id)
    runs = run_submit(store, FakeModel(), sleeps, ("reed", "60"), ("reed", "61"), ("reed", "62"))
    assert [r.status for r in runs] == ["submitted"] * 3
    assert sleeps == [45.0, 45.0]  # between submissions, never before the first


def test_no_pause_is_taken_before_a_job_that_is_refused_anyway(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM))
    add_job(store, "63")
    add_job(store, "64")
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 1)
    run_submit(store, FakeModel(), sleeps, ("reed", "63"), ("reed", "64"))
    assert sleeps == []  # 64 is refused by the cap before the route is opened, so no pause was needed for it


# --- check_routes and login ----------------------------------------------------------------------------


def test_check_routes_prints_one_row_per_route_with_pass_or_fail(store, monkeypatch, cv):
    good = FakeRoute("alpha", host="a.example.test", questions=FORM)
    no_button = FakeRoute("beta", host="b.example.test", questions=FORM, submit_button=False)
    no_job = FakeRoute("gamma", host="c.example.test", questions=FORM)
    routes(monkeypatch, good, no_button, no_job)
    add_job(store, "70", host="a.example.test")
    add_job(store, "71", host="b.example.test")

    rows = {row.route: row for row in apply_manager.check_routes(store=store, decisions=FakeModel(), clock=CLOCK)}

    assert rows["alpha"].result == "PASS" and rows["alpha"].job_id == "reed:70"
    assert rows["alpha"].questions == 4 and rows["alpha"].answered == 4 and rows["alpha"].unresolved == 0
    assert rows["alpha"].screenshot.endswith("form.png")
    assert rows["beta"].result == "FAIL" and "submit button not found" in rows["beta"].note
    assert rows["gamma"].result == "FAIL" and rows["gamma"].job_id == "-" and "no shortlisted job" in rows["gamma"].note
    assert all(r.submitted == 0 for r in (good, no_button, no_job))
    assert "submit" not in good.calls and "submit" not in no_button.calls


def test_check_routes_passes_when_only_free_text_is_pending(store, monkeypatch, cv):
    essay = FormQuestion("t", "Tell us about a project", "textarea", [], True)
    routes(monkeypatch, FakeRoute("alpha", host="a.example.test", questions=[*FORM, essay]))
    add_job(store, "72", host="a.example.test")
    model = FakeModel(text="no answer tags here")  # the writer returns nothing usable

    (row,) = apply_manager.check_routes(store=store, decisions=model, clock=CLOCK)
    assert row.result == "PASS" and "free-text question(s) pending" in row.note and row.unresolved == 1


def test_check_routes_fails_a_form_with_no_questions(store, monkeypatch, cv):
    routes(monkeypatch, FakeRoute("alpha", host="a.example.test", questions=[]))
    add_job(store, "73", host="a.example.test")
    (row,) = apply_manager.check_routes(store=store, decisions=FakeModel(), clock=CLOCK)
    assert row.result == "FAIL" and "no questions read" in row.note


def test_login_runs_the_route_step_or_says_there_is_none(monkeypatch):
    with_step = FakeRoute("alpha", with_login=True)
    without = FakeRoute("beta")
    routes(monkeypatch, with_step, without)
    apply_manager.login("alpha")
    assert with_step.logins == 1
    with pytest.raises(JobBotError, match="has no login step"):
        apply_manager.login("beta")
    with pytest.raises(JobBotError, match="no route named"):
        apply_manager.login("nope")


def test_check_submit_allowed_names_the_reason_before_anyone_is_asked(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM))
    add_job(store, "80")
    apply_manager.check_submit_allowed(("reed", "80"), store=store, clock=CLOCK)  # no refusal
    run_submit(store, FakeModel(), sleeps, ("reed", "80"))
    with pytest.raises(JobBotError, match="already has an application"):
        apply_manager.check_submit_allowed(("reed", "80"), store=store, clock=CLOCK)
    with pytest.raises(JobBotError, match="no job with id"):
        apply_manager.check_submit_allowed(("reed", "999"), store=store, clock=CLOCK)


def test_the_view_a_client_sees_redacts_contacts_bounds_text_and_keeps_paths_under_data(store, monkeypatch, cv):
    question = FormQuestion("t", "Tell us about you, email hr@acme.test", "textarea", [], True)
    routes(monkeypatch, FakeRoute(questions=[question]))
    add_job(store, "90")
    model = FakeModel(text="<answer>Call 07700 900123 or write to hr@acme.test. " + "I led a team of four. " * 80 + "</answer>")
    run_dry(store, model, ("reed", "90"))

    view = apply_manager.view_of(apply_manager.review_for(("reed", "90")))

    assert view["status"] == "filled" and view["route"] == "fake"
    (answer,) = view["answers"]
    assert answer["source"] == "writer" and len(answer["value"]) <= apply_manager.VALUE_CHARS
    assert "07700 900123" not in answer["value"] and "hr@acme.test" not in answer["value"]
    assert answer["value"].startswith("Call [redacted] or write to [redacted].")
    assert "hr@acme.test" not in answer["label"] and "[redacted]" in answer["label"]
    assert view["screenshot"] == "applications/reed-90/form.png"  # under data/: relative
    assert view["cv_pdf"] == cv.name  # the base CV lives outside data/: shown by name only


def test_evidence_that_is_not_plain_json_is_still_recorded(store, monkeypatch, cv, sleeps):
    from datetime import date

    routes(monkeypatch, FakeRoute(questions=FORM, evidence={"reference": "R-7", "when": date(2026, 5, 10)}))
    add_job(store, "95")
    (run,) = run_submit(store, FakeModel(), sleeps, ("reed", "95"))
    assert run.status == "submitted"
    assert json.loads(config.applications_dir().joinpath("reed-95", "evidence.json").read_text())["when"] == "2026-05-10"
    assert json.loads(config.applications_dir().joinpath("reed-95", "run.json").read_text())["status"] == "submitted"


def test_an_answer_the_form_would_not_take_makes_the_run_needs_review_and_nothing_is_sent(store, monkeypatch, cv, sleeps):
    place = FormQuestion("place", "Where are you located?", "select", [], False)
    fake = routes(monkeypatch, FakeRoute(questions=[*FORM, place], refuse=("place",)))[0]
    add_job(store, "100")

    (dry,) = run_dry(store, FakeModel(), ("reed", "100"))
    assert dry.status == "needs_review" and dry.not_filled == ["Where are you located?"]
    assert "place" not in [answer.question_id for answer in dry.answers]
    assert [question.id for question in dry.unresolved] == ["place"]

    (sent,) = run_submit(store, FakeModel(), sleeps, ("reed", "100"))
    assert sent.status == "needs_review" and fake.submitted == 0


def test_the_route_check_fails_a_form_that_would_not_take_an_answer(store, monkeypatch, cv):
    place = FormQuestion("place", "Where are you located?", "select", [], False)
    routes(monkeypatch, FakeRoute("alpha", host="a.example.test", questions=[*FORM, place], refuse=("place",)))
    add_job(store, "101", host="a.example.test")
    (row,) = apply_manager.check_routes(store=store, decisions=FakeModel(), clock=CLOCK)
    assert row.result == "FAIL" and "1 answer(s) did not go into the form" in row.note


def test_an_optional_equal_opportunity_answer_the_form_would_not_take_is_left_blank_without_blocking():
    from jobbot.contracts import Answer, ApplicationRun, FormQuestion
    from jobbot.managers.apply_manager import _set_aside

    religion = FormQuestion("r", "If applicable please specify your religion or belief?", "select", [], False)
    city = FormQuestion("c", "Where are you located?", "select", [], True)
    run = ApplicationRun.__new__(ApplicationRun)
    run.answers = [Answer("r", "Prefer not to say", "default", 1.0), Answer("c", "Wolverhampton", "bank", 1.0)]
    run.unresolved = []
    _set_aside(run, [religion, city])
    assert run.answers == []
    assert run.not_filled == ["Where are you located?"]
    assert [q.id for q in run.unresolved] == ["c"]


def test_a_url_check_dry_runs_any_advert_without_submitting(store, monkeypatch, cv):
    route = FakeRoute("alpha", host="a.example.test", questions=FORM)
    routes(monkeypatch, route)
    row = apply_manager.check_url("https://a.example.test/jobs/77", store=store, decisions=FakeModel(), clock=CLOCK)
    assert row.route == "alpha" and row.result == "PASS"
    assert not route.submitted


def test_a_url_no_route_takes_is_reported_as_manual(store, monkeypatch):
    routes(monkeypatch, FakeRoute("alpha", host="a.example.test", questions=FORM))
    row = apply_manager.check_url("https://careers.acme.test/jobs/1", store=store, decisions=FakeModel(), clock=CLOCK)
    assert row.route == "manual" and row.result == "FAIL"


def test_a_submit_the_site_refuses_is_failed_not_recorded_and_can_be_tried_again(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM, evidence={"confirmed": False, "form_still_open": True}))[0]
    add_job(store, "21")

    (run,) = run_submit(store, FakeModel(), sleeps, ("reed", "21"))

    assert run.status == "failed" and "did not accept the form" in run.error and fake.submitted == 1
    assert not store.job_is_applied(("reed", "21"))
    assert not application_access.submission_in_progress(("reed", "21"))


def test_a_submission_is_committed_so_a_new_connection_sees_it(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM))
    add_job(store, "22")
    run_submit(store, FakeModel(), sleeps, ("reed", "22"))
    from jobbot.resource_access import job_store

    with job_store.JobStore(store.path) as fresh:
        assert fresh.job_is_applied(("reed", "22"))


def test_a_captcha_after_submit_is_reported_as_apply_by_hand_and_not_recorded(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM, evidence={"confirmed": False, "captcha": True, "form_still_open": True}))
    add_job(store, "23")
    (run,) = run_submit(store, FakeModel(), sleeps, ("reed", "23"))
    assert run.status == "failed" and "CAPTCHA" in run.error
    assert not store.job_is_applied(("reed", "23"))


def test_auto_sends_route_able_jobs_until_the_daily_cap_and_skips_ones_that_need_a_person(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    for ext in ("31", "32", "33"):
        add_job(store, ext)
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 2)
    runs = apply_manager.auto(store=store, decisions=FakeModel(), clock=CLOCK, sleep=sleeps.append, jitter=lambda: 1.0)
    assert [run.status for run in runs] == ["submitted", "submitted"] and fake.submitted == 2
    assert len(store.applications_applied_on(TODAY)) == 2


def test_auto_max_sent_stops_the_run_early_so_the_day_can_be_split(store, monkeypatch, cv, sleeps):
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    for ext in ("41", "42", "43"):
        add_job(store, ext)
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 3)
    runs = apply_manager.auto(store=store, decisions=FakeModel(), clock=CLOCK, sleep=sleeps.append, jitter=lambda: 1.0, max_sent=1)
    assert [run.status for run in runs] == ["submitted"] and fake.submitted == 1


def test_auto_leaves_out_jobs_in_other_countries_and_jobs_already_applied(store, monkeypatch):
    routes(monkeypatch, FakeRoute(questions=FORM))
    job = add_job(store, "41")
    assert apply_manager._suits_location(job)  # "Remote UK"
    from dataclasses import replace

    assert not apply_manager._suits_location(replace(job, location="Remote, France; Remote, Germany"))
    assert apply_manager._suits_location(replace(job, location="London, England"))
    assert [j.key for j in apply_manager.auto_candidates(store)] == [job.key]


def test_a_site_waiting_for_an_emailed_code_is_not_recorded_as_applied(store, monkeypatch, cv, sleeps):
    routes(monkeypatch, FakeRoute(questions=FORM, evidence={"confirmed": False, "email_code": True}))
    add_job(store, "24")
    (run,) = run_submit(store, FakeModel(), sleeps, ("reed", "24"))
    assert run.status == "failed" and "security code" in run.error
    assert not store.job_is_applied(("reed", "24"))


class _WalkedAndStopped(FakeRoute):
    """A route like LinkedIn's: it reads later steps, keeps what it asked and answered, then stops on a blank required one."""

    def fill(self, answers, cv_path):
        self.extra_questions = [
            FormQuestion("later-1", "Years with Python?", "text", [], True),
            FormQuestion("later-2", "Are you comfortable working onsite?", "radio", ["Yes", "No"], True),
        ]
        self.extra_answers = [Answer("later-1", "2", "bank", 1.0)]
        raise JobBotError("linkedin: step 3 asks for Are you comfortable working onsite?, with no answer; nothing was sent")


def test_a_walk_that_stops_on_a_later_step_still_records_that_steps_questions_and_answers(store, monkeypatch, cv):
    routes(monkeypatch, _WalkedAndStopped(questions=FORM))
    add_job(store, "7")
    (run,) = run_dry(store, FakeModel(), ("reed", "7"))
    assert run.status == "failed" and "nothing was sent" in run.error
    assert [q.id for q in run.questions][-2:] == ["later-1", "later-2"]
    assert [a.question_id for a in run.answers][-1] == "later-1"
    assert [q.id for q in run.unresolved] == ["later-2"]
    record = json.loads((config.applications_dir() / "reed-7" / "run.json").read_text())
    assert [q["id"] for q in record["questions"]][-1] == "later-2"
