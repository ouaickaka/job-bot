"""Apply routes without a browser: which URLs each route takes, the field reader's grouping and label rules, the registry, and
the sign-in step. Offline; these run even where Chromium is not installed."""

from __future__ import annotations

import pytest

from jobbot.contracts import JobBotError
from jobbot.resource_access import application_access
from jobbot.resource_access.applications import adapters, register_all
from jobbot.resource_access.applications.reed import ReedRoute
from jobbot.resource_access.applications.shared import clean_label, group_controls, host_is, with_path_suffix
from jobbot.resource_access.applications.smartrecruiters import SmartRecruitersRoute
from tests.apply_support import routes as use_routes
from tests.fakes import FakeRoute


def _field(i, **overrides):
    field = {
        "i": i, "tag": "input", "type": "text", "role": "", "name": "", "id": "", "value": "", "label": "", "group": "",
        "nearby": "", "filled": False, "required": False, "options": [], "sel": f"#f{i}",
    }  # fmt: skip
    field.update(overrides)
    return field


# --- which URLs each route takes --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "url"),
    [
        ("ashby", "https://jobs.ashbyhq.com/acme/3f2a-19c0/application"),
        ("ashby", "https://jobs.ashbyhq.com/acme/3f2a-19c0"),
        ("greenhouse", "https://boards.greenhouse.io/acme/jobs/4001"),
        ("greenhouse", "https://job-boards.greenhouse.io/acme/jobs/4001"),
        ("greenhouse", "https://job-boards.eu.greenhouse.io/acme/jobs/4001"),
        ("greenhouse", "https://grnh.se/abc123"),
        ("greenhouse", "https://careers.acme.test/roles/ai-engineer?gh_jid=4001"),
        ("lever", "https://jobs.lever.co/acme/0b1c-2d3e"),
        ("workable", "https://apply.workable.com/acme/j/ABC123/"),
        ("smartrecruiters", "https://jobs.smartrecruiters.com/Acme/743999-ai-engineer"),
        ("reed", "https://www.reed.co.uk/jobs/senior-ai-engineer/45001"),
        ("linkedin", "https://www.linkedin.com/jobs/view/3912345678/"),
    ],
)
def test_a_route_takes_its_own_urls(route, url):
    registry = {adapter.name: adapter for adapter in [*adapters(), ReedRoute(), SmartRecruitersRoute()]}  # kept, not registered
    assert registry[route].detect(url) is True


@pytest.mark.parametrize(
    ("route", "url"),
    [
        ("ashby", "https://jobs.ashbyhq.com.evil.test/acme/1/application"),
        ("ashby", "https://notjobs.ashbyhq.com/acme/1"),
        ("greenhouse", "https://boards.greenhouse.io.evil.test/acme/jobs/1"),
        ("greenhouse", "https://careers.acme.test/roles/ai-engineer"),
        ("lever", "https://api.lever.co/v0/postings/acme"),
        ("workable", "https://acme.workable.com/j/ABC123"),
        ("reed", "https://www.reed.co.uk/jobs"),
        ("reed", "https://www.reed.co.uk/search?keywords=ai"),
        ("linkedin", "https://www.linkedin.com/jobs/search/?keywords=ai"),
        ("linkedin", "https://www.linkedin.com/in/kakapatel/"),
        ("linkedin", "https://www.linkedin.com/jobs/view/not-a-number/"),
    ],
)
def test_a_route_refuses_other_hosts_and_other_pages_on_its_host(route, url):
    registry = {adapter.name: adapter for adapter in [*adapters(), ReedRoute(), SmartRecruitersRoute()]}  # kept, not registered
    assert registry[route].detect(url) is False


def test_workday_icims_taleo_and_company_sites_stay_manual(monkeypatch):
    monkeypatch.setattr(application_access, "ROUTES", [])
    register_all()
    for url in (
        "https://acme.wd3.myworkdayjobs.com/en-US/careers/job/London/AI-Engineer_R1",
        "https://acme.icims.com/jobs/1234/ai-engineer/job",
        "https://acme.taleo.net/careersection/2/jobdetail.ftl?job=1",
        "https://www.acme.test/careers/ai-engineer",
    ):
        assert application_access.select_route(url, "external") is None, url


def test_linkedin_is_only_taken_for_easy_apply_adverts(monkeypatch):
    monkeypatch.setattr(application_access, "ROUTES", [])
    register_all()
    url = "https://www.linkedin.com/jobs/view/3912345678/"
    assert application_access.select_route(url, "linkedin_easy_apply").name == "linkedin"
    assert application_access.select_route(url, "external") is None


def test_register_all_adds_each_route_once_and_keeps_the_others(monkeypatch):
    other = FakeRoute("other")
    monkeypatch.setattr(application_access, "ROUTES", [other])
    register_all()
    register_all()
    names = [route.name for route in application_access.ROUTES]
    assert names == ["other", "ashby", "greenhouse", "lever", "workable", "linkedin"]


def test_a_route_with_no_login_step_says_so(monkeypatch):
    monkeypatch.setattr(application_access, "ROUTES", [])
    register_all()
    from jobbot.managers import apply_manager

    with pytest.raises(JobBotError, match="has no login step"):
        apply_manager.login("ashby")


def test_the_login_route_is_the_one_that_keeps_a_session():
    persistent = sorted(route.name for route in adapters() if getattr(route, "persistent", False))
    with_login = sorted(route.name for route in adapters() if callable(getattr(route, "login", None)))
    assert persistent == with_login == ["linkedin"]


def test_reed_adverts_are_applied_to_by_hand_while_the_reed_route_is_off(monkeypatch):
    monkeypatch.setattr(application_access, "ROUTES", [])
    register_all()
    assert application_access.select_route("https://www.reed.co.uk/jobs/senior-ai-engineer/45001", "reed") is None


def test_use_routes_helper_replaces_the_registry(monkeypatch):
    use_routes(monkeypatch, FakeRoute("only"))
    assert [route.name for route in application_access.ROUTES] == ["only"]


# --- URL helpers ------------------------------------------------------------------------------------------


def test_host_matching_is_on_the_host_and_its_subdomains_only():
    assert host_is("https://www.reed.co.uk/jobs/1", ("reed.co.uk",))
    assert host_is("https://reed.co.uk/jobs/1", ("reed.co.uk",))
    assert not host_is("https://reed.co.uk.evil.test/jobs/1", ("reed.co.uk",))
    assert not host_is("https://evilreed.co.uk/jobs/1", ("reed.co.uk",))


@pytest.mark.parametrize(
    ("url", "segment", "expected"),
    [
        ("https://jobs.ashbyhq.com/acme/1", "application", "https://jobs.ashbyhq.com/acme/1/application"),
        ("https://jobs.ashbyhq.com/acme/1/", "application", "https://jobs.ashbyhq.com/acme/1/application"),
        ("https://jobs.ashbyhq.com/acme/1/application", "application", "https://jobs.ashbyhq.com/acme/1/application"),
        ("https://apply.workable.com/acme/j/ABC/", "apply/", "https://apply.workable.com/acme/j/ABC/apply/"),
        ("https://jobs.lever.co/acme/1?lever-source=x", "apply", "https://jobs.lever.co/acme/1/apply?lever-source=x"),
    ],
)
def test_the_form_suffix_is_added_once(url, segment, expected):
    assert with_path_suffix(url, segment) == expected


# --- the field reader's pure rules ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Name *", "Name"),
        ("Full name\u2731", "Full name"),
        ("Phone (optional)", "Phone"),
        ("  Email   address  ", "Email address"),
        ("Cover letter (optional)", "Cover letter"),
        ("", ""),
        (None, ""),
        ("x" * 400, "x" * 300),
    ],
)
def test_labels_are_cleaned_for_a_person_to_read(text, expected):
    assert clean_label(text) == expected


def test_a_radio_group_is_one_question_with_its_options_and_any_required_mark():
    controls = group_controls(
        [
            _field(0, type="radio", name="rtw", value="Yes", label="Yes", group="Do you have the right to work? *", required=True),
            _field(1, type="radio", name="rtw", value="No", label="No", group="Do you have the right to work? *", required=True),
        ]
    )
    question = controls[0].question
    assert (question.kind, question.label, question.options, question.required) == (
        "radio",
        "Do you have the right to work?",
        ["Yes", "No"],
        True,
    )
    assert controls[0].selectors == ["#f0", "#f1"]


def test_a_single_checkbox_is_a_consent_question_with_no_options():
    controls = group_controls([_field(0, type="checkbox", name="privacy", label="I agree to the privacy notice *", required=True)])
    question = controls[0].question
    assert (question.kind, question.label, question.options, question.required) == ("checkbox", "I agree to the privacy notice", [], True)


def test_a_drop_down_lists_its_options_and_a_combobox_lists_none():
    controls = group_controls(
        [
            _field(0, tag="select", type="select", name="a", label="Gender", options=["Male", "Female"]),
            _field(1, tag="input", type="text", role="combobox", name="b", label="Location", required=True),
        ]
    )
    assert (controls[0].question.kind, controls[0].question.options) == ("select", ["Male", "Female"])
    assert (controls[1].question.kind, controls[1].question.options, controls[1].question.required) == ("select", [], True)


def test_a_label_that_sits_beside_the_field_is_used_when_the_field_has_none():
    controls = group_controls([_field(0, type="text", name="q9", nearby="Describe a project you led *")])
    assert controls[0].question.label == "Describe a project you led"


def test_question_ids_stay_unique_when_two_fields_share_a_name():
    controls = group_controls([_field(0, name="address", label="Address line 1"), _field(1, name="address", label="Address line 2")])
    ids = [control.question.id for control in controls]
    assert ids == ["address", "address-2"]


def test_a_file_field_is_a_file_question_even_when_it_is_hidden():
    controls = group_controls([_field(0, type="file", name="resume", label="Resume *", required=True)])
    assert (controls[0].question.kind, controls[0].question.required) == ("file", True)


def test_a_field_with_no_label_is_named_by_its_name_then_by_position():
    controls = group_controls([_field(3, name="", id="", label="")])
    assert controls[0].question.id == "field-3"
    assert controls[0].question.label == "question"


def test_a_filled_control_is_recorded_so_a_required_prefilled_field_is_not_blank():
    controls = group_controls([_field(0, name="firstName", label="First name", value="Kaka", filled=True, required=True)])
    assert controls[0].filled is True


def test_smartrecruiters_adverts_are_applied_to_by_hand_while_its_route_is_off(monkeypatch):
    monkeypatch.setattr(application_access, "ROUTES", [])
    register_all()
    assert application_access.select_route("https://jobs.smartrecruiters.com/Acme/743999-ai-engineer", "external") is None
