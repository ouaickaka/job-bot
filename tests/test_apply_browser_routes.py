"""Browser route tests: each route against its fixture form on the local form server (127.0.0.1 only, no job site).

Per route: the questions are read with the right kinds, options and required flags; answers go into the fields (read back from
the DOM); the CV is attached; a screenshot is written; the submit button is found; and nothing is submitted. The fixture server
counts posts, so a count of zero is the proof that no submit click happened. Skipped when Chromium is not installed for
Playwright (`uv run playwright install chromium`).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from jobbot.contracts import Answer, Assessment, JobBotError, Posting, Screening, StoredJob
from jobbot.managers import apply_manager
from jobbot.resource_access.applications.ashby import AshbyRoute
from jobbot.resource_access.applications.greenhouse import GreenhouseRoute
from jobbot.resource_access.applications.lever import LeverRoute
from jobbot.resource_access.applications.linkedin import LinkedInRoute
from jobbot.resource_access.applications.reed import ReedRoute
from jobbot.resource_access.applications.smartrecruiters import SmartRecruitersRoute
from jobbot.resource_access.applications.workable import WorkableRoute
from jobbot.utilities import config
from tests import apply_support
from tests.conftest import NOW
from tests.form_server import FormServer

PNG_MAGIC = b"\x89PNG"
PHONE = "07739049134"
EMAIL = "ouaickaka@icloud.com"


@pytest.fixture(scope="session")
def chromium() -> Iterator[bool]:
    """Skips the browser tests unless Chromium launches for Playwright."""
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        with sync_api.sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
    except Exception as exc:  # the first line says what is missing
        pytest.skip(
            f"Chromium is not installed for Playwright (run `uv run playwright install chromium`): {str(exc).splitlines()[0][:150]}"
        )
    yield True


@pytest.fixture(scope="session")
def site() -> Iterator[FormServer]:
    server = FormServer().start()
    yield server
    server.close()


@pytest.fixture
def fresh_site(site: FormServer) -> FormServer:
    site.reset()
    return site


@pytest.fixture
def cv(tmp_path: Path) -> Path:
    path = tmp_path / "cv.pdf"
    path.write_bytes(b"%PDF-1.4 test cv")
    return path


def _job(source: str, url: str, ext_id: str = "1") -> StoredJob:
    return StoredJob(source=source, ext_id=ext_id, url=url, apply_type=source)


def _never_submit() -> dict[str, Any]:
    raise AssertionError("submit() was called in a dry run")


def _answers(questions, values: dict[str, str], cv: Path) -> list[Answer]:
    """The answers a test gives: the listed values by label, and the CV for every file question."""
    answers = []
    for question in questions:
        if question.kind == "file":
            answers.append(Answer(question.id, str(cv), "cv", 1.0))
        elif question.label in values:
            answers.append(Answer(question.id, values[question.label], "bank", 1.0))
    return answers


@dataclass(frozen=True)
class Case:
    name: str
    route: type
    path: str
    expected: dict[str, tuple[str, bool]]  # label -> (kind, required), for every field the page has
    values: dict[str, str]  # label -> answer
    fields: dict[str, str]  # label -> selector whose value must read back as the answer
    file_label: str
    file_selector: str
    options: dict[str, list[str]] = field(default_factory=dict)
    checked: dict[str, str] = field(default_factory=dict)  # label -> selector of the radio that must be ticked


ATS_CASES = [
    Case(
        name="ashby",
        route=AshbyRoute,
        path="/ashby/abc123",
        expected={
            "Name": ("text", True),
            "Email": ("text", True),
            "Phone": ("text", False),
            "Resume": ("file", True),
            "LinkedIn Profile": ("text", False),
            "Are you legally authorised to work in the UK?": ("radio", True),
            "Why are you interested in this role?": ("textarea", True),
            "I agree to the privacy notice": ("checkbox", True),
        },
        values={
            "Name": "Kaka Patel",
            "Email": EMAIL,
            "Phone": PHONE,
            "LinkedIn Profile": "https://linkedin.com/in/kakapatel",
            "Are you legally authorised to work in the UK?": "Yes",
            "Why are you interested in this role?": "The team builds agent workflows I have shipped.",
        },
        fields={
            "Name": "#_systemfield_name",
            "Email": "#_systemfield_email",
            "Phone": "#_systemfield_phone",
            "LinkedIn Profile": "#_systemfield_linkedin",
            "Why are you interested in this role?": "#q_why",
        },
        file_label="Resume",
        file_selector="#_systemfield_resume",
        options={"Are you legally authorised to work in the UK?": ["Yes", "No"]},
        checked={"Are you legally authorised to work in the UK?": "input[name=q_rtw][value=Yes]"},
    ),
    Case(
        name="greenhouse",
        route=GreenhouseRoute,
        path="/greenhouse/acme/jobs/1",
        expected={
            "First Name": ("text", True),
            "Last Name": ("text", True),
            "Email": ("text", True),
            "Phone": ("text", False),
            "Resume/CV": ("file", True),
            "Are you legally authorized to work in the UK?": ("select", True),
            "Will you now or in the future require sponsorship?": ("select", True),
            "LinkedIn Profile": ("text", False),
            "Why do you want to work at Acme?": ("textarea", True),
            "Gender": ("select", False),
        },
        values={
            "First Name": "Kaka",
            "Last Name": "Patel",
            "Email": EMAIL,
            "Phone": PHONE,
            "Are you legally authorized to work in the UK?": "Yes",
            "Will you now or in the future require sponsorship?": "No",
            "LinkedIn Profile": "https://linkedin.com/in/kakapatel",
            "Why do you want to work at Acme?": "Agent workflows in a regulated business.",
            "Gender": "Decline To Self Identify",
        },
        fields={
            "First Name": "#first_name",
            "Last Name": "#last_name",
            "Email": "#email",
            "Phone": "#phone",
            "Are you legally authorized to work in the UK?": "#question_1",
            "Will you now or in the future require sponsorship?": "#question_4",
            "LinkedIn Profile": "#question_2",
            "Why do you want to work at Acme?": "#question_3",
            "Gender": "#gender",
        },
        file_label="Resume/CV",
        file_selector="#resume",
        options={
            "Are you legally authorized to work in the UK?": ["Yes", "No"],
            "Will you now or in the future require sponsorship?": ["Yes", "No"],
            "Gender": ["Male", "Female", "Decline To Self Identify"],
        },
    ),
    Case(
        name="lever",
        route=LeverRoute,
        path="/lever/acme/abc",
        expected={
            "Full name": ("text", True),
            "Email": ("text", True),
            "Phone": ("text", False),
            "Current company": ("text", False),
            "LinkedIn": ("text", False),
            "Resume/CV": ("file", True),
            "Do you have the right to work in the UK?": ("select", True),
            "Will you now or in the future require sponsorship?": ("radio", True),
            "Anything else we should know?": ("textarea", False),
        },
        values={
            "Full name": "Kaka Patel",
            "Email": EMAIL,
            "Phone": PHONE,
            "LinkedIn": "https://linkedin.com/in/kakapatel",
            "Do you have the right to work in the UK?": "Yes",
            "Will you now or in the future require sponsorship?": "No",
        },
        fields={
            "Full name": "#name",
            "Email": "#email",
            "Phone": "#phone",
            "LinkedIn": "#linkedin",
            "Do you have the right to work in the UK?": 'select[name="cards[a1][field0]"]',
        },
        file_label="Resume/CV",
        file_selector="#resume",
        options={
            "Do you have the right to work in the UK?": ["Yes", "No"],
            "Will you now or in the future require sponsorship?": ["Yes", "No"],
        },
        checked={"Will you now or in the future require sponsorship?": 'input[name="cards[a1][field1]"][value="No"]'},
    ),
    Case(
        name="workable",
        route=WorkableRoute,
        path="/workable/acme/j/ABC123/",
        expected={
            "First name": ("text", True),
            "Last name": ("text", True),
            "Email": ("text", True),
            "Phone": ("text", False),
            "Resume": ("file", True),
            "LinkedIn profile": ("text", False),
            "Are you eligible to work in the UK without sponsorship?": ("select", True),
            "I consent to my data being processed for this application": ("checkbox", True),
        },
        values={
            "First name": "Kaka",
            "Last name": "Patel",
            "Email": EMAIL,
            "Phone": PHONE,
            "LinkedIn profile": "https://linkedin.com/in/kakapatel",
            "Are you eligible to work in the UK without sponsorship?": "Yes",
        },
        fields={
            "First name": "#firstname",
            "Last name": "#lastname",
            "Email": "#email",
            "Phone": "#phone",
            "LinkedIn profile": "#linkedin",
            "Are you eligible to work in the UK without sponsorship?": "#eligible",
        },
        file_label="Resume",
        file_selector="#resume",
        options={"Are you eligible to work in the UK without sponsorship?": ["Yes", "No"]},
    ),
    Case(
        name="smartrecruiters",
        route=SmartRecruitersRoute,
        path="/smartrecruiters/acme/743-ai-engineer",
        expected={
            "First name": ("text", True),
            "Last name": ("text", True),
            "Email": ("text", True),
            "Phone number": ("text", False),
            "Attach your CV": ("file", True),
            "How many years of experience do you have with Python?": ("number", True),
            "Do you have the right to work in the UK?": ("radio", True),
        },
        values={
            "First name": "Kaka",
            "Last name": "Patel",
            "Email": EMAIL,
            "Phone number": PHONE,
            "How many years of experience do you have with Python?": "2",
            "Do you have the right to work in the UK?": "Yes",
        },
        fields={
            "First name": "#firstName",
            "Last name": "#lastName",
            "Email": "#email",
            "Phone number": "#phone",
            "How many years of experience do you have with Python?": "#years",
        },
        file_label="Attach your CV",
        file_selector="#attachment",
        options={"Do you have the right to work in the UK?": ["Yes", "No"]},
        checked={"Do you have the right to work in the UK?": "input[name=rtw][value=Yes]"},
    ),
    Case(
        name="reed",
        route=ReedRoute,
        path="/reed/jobs/senior-ai-engineer/1",
        expected={
            "Choose your CV": ("radio", True),
            "Upload CV": ("file", False),
            "Do you hold a full UK driving licence?": ("select", True),
            "Cover letter": ("textarea", False),
            "Why are you interested in this role?": ("textarea", True),
        },
        values={
            "Choose your CV": "Kaka Patel CV 2026",
            "Do you hold a full UK driving licence?": "Yes",
            "Why are you interested in this role?": "Agent workflows in a regulated business.",
        },
        fields={
            "Do you hold a full UK driving licence?": "#licence",
            "Why are you interested in this role?": "#why",
        },
        file_label="Upload CV",
        file_selector="#cv_upload",
        options={
            "Choose your CV": ["Kaka Patel CV 2026", "Upload a new CV"],
            "Do you hold a full UK driving licence?": ["Yes", "No"],
        },
        checked={"Choose your CV": "input[name=cv_choice][value=saved]"},
    ),
]


@pytest.mark.parametrize("case", ATS_CASES, ids=lambda case: case.name)
def test_route_reads_fills_and_leaves_the_submit_button_alone(case: Case, chromium, fresh_site: FormServer, cv: Path, tmp_path: Path):
    route = case.route(hosts=("127.0.0.1",))
    route.submit = _never_submit  # a dry run must not reach submit(); the assertion above fails the test if it does
    try:
        route.open(_job(case.name, fresh_site.url(case.path)))
        questions = route.read_questions()

        assert {question.label: (question.kind, question.required) for question in questions} == case.expected
        assert {question.label: question.options for question in questions if question.options} == case.options

        route.fill(_answers(questions, case.values, cv), cv)
        page = route.page
        for label, selector in case.fields.items():
            assert page.locator(selector).input_value() == case.values[label], label
        for selector in case.checked.values():
            assert page.locator(selector).is_checked(), selector
        assert page.locator(case.file_selector).evaluate("element => element.files.length") == 1

        shot = tmp_path / "shots" / f"{case.name}.png"
        route.screenshot(shot)
        assert shot.read_bytes()[:4] == PNG_MAGIC
        assert route.submit_button_found() is True
    finally:
        route.close()
    assert fresh_site.submits(case.name) == 0


def test_greenhouse_react_select_options_are_read_by_opening_and_closing_the_menu(chromium, fresh_site: FormServer, cv: Path):
    route = GreenhouseRoute(hosts=("127.0.0.1",))
    route.submit = _never_submit
    try:
        route.open(_job("greenhouse", fresh_site.url("/greenhouse/acme/jobs/1"), ext_id="1"))
        questions = {question.id: question for question in route.read_questions()}
        assert questions["question_4"].kind == "select" and questions["question_4"].options == ["Yes", "No"]
        assert route.page.locator(".select__menu").is_hidden()  # Escape closed the menu the read opened

        route.fill([Answer("question_4", "No", "bank", 1.0)], cv)

        assert route.page.locator("#question_4").input_value() == "No"
        assert route.page.locator(".select__menu").is_hidden()
    finally:
        route.close()
    assert fresh_site.submits("greenhouse") == 0


def test_greenhouse_embedded_in_a_company_page_reads_the_frame_form(chromium, fresh_site: FormServer):
    route = GreenhouseRoute(hosts=("127.0.0.1",))
    try:
        route.open(_job("greenhouse", fresh_site.url("/careers?gh_jid=4001"), ext_id="4001"))
        labels = [question.label for question in route.read_questions()]
        assert labels[:2] == ["First Name", "Last Name"]  # the iframe's form, not the company page
        assert route.submit_button_found() is True
    finally:
        route.close()
    assert fresh_site.submits("greenhouse") == 0


# --- LinkedIn Easy Apply: a modal with four steps -------------------------------------------------------


def _linkedin(site: FormServer, cv: Path) -> tuple[LinkedInRoute, list[Answer]]:
    route = LinkedInRoute(hosts=("127.0.0.1",))
    route.submit = _never_submit
    contact = [Answer("email", EMAIL, "bank", 1.0), Answer("phone", PHONE, "bank", 1.0)]
    return route, contact


def test_linkedin_reads_the_first_step_and_walks_the_modal_to_submit_without_clicking_it(chromium, fresh_site, cv, tmp_path):
    route, contact = _linkedin(fresh_site, cv)
    try:
        route.open(_job("linkedin", fresh_site.url("/jobs/view/12345/"), ext_id="12345"))
        first = route.read_questions()
        assert {question.label: (question.kind, question.required) for question in first} == {
            "First name": ("text", True),
            "Email address": ("text", True),
            "Mobile phone number": ("text", True),
        }
        assert route.submit_button_found() is False  # the modal is on its first step

        answers = contact + [
            Answer("firstName", "Kaka", "bank", 1.0),
            Answer("resume", str(cv), "cv", 1.0),
            Answer("pythonYears", "2", "bank", 1.0),
            Answer("rtw", "Yes", "bank", 1.0),
        ]
        route.fill(answers, cv)

        assert route.submit_button_found() is True  # walked to the review step, Submit application visible
        assert route.page.locator("#modal").is_visible()
        shot = tmp_path / "shots" / "linkedin.png"
        route.screenshot(shot)
        assert shot.read_bytes()[:4] == PNG_MAGIC
    finally:
        route.close()
    assert fresh_site.submits("linkedin") == 0


def test_linkedin_stops_before_submit_when_a_later_required_question_has_no_answer(chromium, fresh_site, cv):
    route, contact = _linkedin(fresh_site, cv)
    try:
        route.open(_job("linkedin", fresh_site.url("/jobs/view/12345/"), ext_id="12345"))
        route.read_questions()
        answers = contact + [Answer("resume", str(cv), "cv", 1.0), Answer("rtw", "Yes", "bank", 1.0)]  # no Python years
        with pytest.raises(JobBotError, match="How many years of Python experience"):
            route.fill(answers, cv)
        assert route.submit_button_found() is False
    finally:
        route.close()
    assert fresh_site.submits("linkedin") == 0


def test_linkedin_stops_when_the_first_step_is_not_complete(chromium, fresh_site, cv):
    route = LinkedInRoute(hosts=("127.0.0.1",))
    route.submit = _never_submit
    try:
        route.open(_job("linkedin", fresh_site.url("/jobs/view/12345/"), ext_id="12345"))
        route.read_questions()
        with pytest.raises(JobBotError, match="did not move past step 1"):
            route.fill([Answer("email", EMAIL, "bank", 1.0)], cv)  # the phone number is required and missing
    finally:
        route.close()
    assert fresh_site.submits("linkedin") == 0


def test_linkedin_leave_dismisses_the_modal_and_discards_the_draft(chromium, fresh_site, cv):
    route, contact = _linkedin(fresh_site, cv)
    try:
        route.open(_job("linkedin", fresh_site.url("/jobs/view/12345/"), ext_id="12345"))
        route.read_questions()
        route.fill(
            contact + [Answer("resume", str(cv), "cv", 1.0), Answer("pythonYears", "2", "bank", 1.0), Answer("rtw", "Yes", "bank", 1.0)], cv
        )
        assert route.submit_button_found() is True

        route.leave()  # what close() does first

        assert route.page.locator("#modal").is_hidden()
    finally:
        route.close()
    assert fresh_site.submits("linkedin") == 0


# --- sign-in: a visible browser on the sign-in page, a persistent profile kept under data/browser/ -----------


def test_linkedin_login_waits_for_the_feed_and_keeps_its_profile(chromium, fresh_site, data_dir):
    LinkedInRoute(hosts=("127.0.0.1",)).login(start_url=fresh_site.url("/feed/"), headless=True)

    assert (data_dir / "browser" / "linkedin").is_dir()


def test_reed_login_returns_once_the_page_has_left_the_sign_in_address(chromium, fresh_site, data_dir):
    ReedRoute(hosts=("127.0.0.1",)).login(start_url=fresh_site.url("/reed/jobs/1"), headless=True)

    assert (data_dir / "browser" / "reed").is_dir()


# --- the apply manager, with the Greenhouse route on the local fixture -----------------------------------


def _stored_greenhouse_job(store, url: str) -> StoredJob:
    posting = Posting(
        "greenhouse", "acme:1", "Senior AI Engineer", "Acme", "Remote UK", url, "greenhouse", description="Python and LLM agents."
    )
    with store.transaction():
        store.insert_job(posting, Assessment(80, "ok"), NOW)
        store.save_screening(("greenhouse", "acme:1"), Screening(0.9, "senior", 3.0, 0.1, 100, "shortlist"))
    return store.find_job(("greenhouse", "acme:1"))


def test_dry_run_through_the_manager_fills_the_form_and_never_submits(chromium, fresh_site, store, cv, monkeypatch):
    monkeypatch.setattr(config, "BASE_CV_PDF", cv)
    apply_support.routes(monkeypatch, GreenhouseRoute(hosts=("127.0.0.1",)))
    job = _stored_greenhouse_job(store, fresh_site.url("/greenhouse/acme/jobs/1"))

    runs = apply_manager.dry_run([job.key], store=store, decisions=apply_support.FakeModel(), clock=apply_support.CLOCK)

    run = runs[0]
    assert (run.route, run.status) == ("greenhouse", "filled"), (run.error, [question.label for question in run.unresolved])
    assert Path(run.screenshots[0]).read_bytes()[:4] == PNG_MAGIC
    assert run.evidence is None
    assert fresh_site.submits("greenhouse") == 0


def test_submit_through_the_manager_posts_once_after_its_gates(chromium, fresh_site, store, cv, monkeypatch):
    monkeypatch.setattr(config, "BASE_CV_PDF", cv)
    apply_support.routes(monkeypatch, GreenhouseRoute(hosts=("127.0.0.1",)))
    job = _stored_greenhouse_job(store, fresh_site.url("/greenhouse/acme/jobs/1"))
    sleeps: list[float] = []

    runs = apply_support.run_submit(store, apply_support.FakeModel(), sleeps, job.key)

    run = runs[0]
    assert run.status == "submitted", run.error
    assert fresh_site.submits("greenhouse") == 1
    assert "Thanks for applying" in run.evidence["text"]
