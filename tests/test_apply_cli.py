"""CLI wiring for `jobbot apply`: modes, usage errors, exit codes and the printed tables. The managers are replaced."""

from __future__ import annotations

import pytest

from jobbot.clients import cli
from jobbot.contracts import ApplicationRun, JobBotError
from jobbot.managers import apply_manager


def _run(status: str = "filled", error: str | None = None) -> ApplicationRun:
    return ApplicationRun(("reed", "1"), "fake", status, error=error)


@pytest.fixture
def calls(monkeypatch):
    seen: dict = {}

    def recorder(name, result):
        def fake(*args, **kwargs):
            seen[name] = (args, kwargs)
            return result

        return fake

    monkeypatch.setattr(apply_manager, "dry_run", recorder("dry_run", [_run()]))
    monkeypatch.setattr(apply_manager, "submit", recorder("submit", [_run("submitted")]))
    monkeypatch.setattr(apply_manager, "check_routes", recorder("check_routes", []))
    monkeypatch.setattr(apply_manager, "login", recorder("login", None))
    return seen


def test_apply_help_lists_every_mode_flag(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["apply", "--help"])
    assert exit_info.value.code == 0
    text = capsys.readouterr().out
    for flag in ("--dry-run", "--submit", "--route", "--job", "--check-routes", "--login"):
        assert flag in text


def test_apply_without_a_mode_is_a_dry_run_over_todays_picks(calls):
    assert cli.main(["apply"]) == 0
    assert "submit" not in calls
    assert calls["dry_run"][0] == (None,) and calls["dry_run"][1]["route"] is None


def test_submit_is_only_used_when_asked_for(calls):
    assert cli.main(["apply", "--submit"]) == 0
    assert "dry_run" not in calls and calls["submit"][0] == (None,)


def test_dry_run_and_submit_together_are_a_usage_error(calls):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["apply", "--dry-run", "--submit"])
    assert exit_info.value.code == 2 and calls == {}


def test_a_named_job_and_route_are_passed_through(calls):
    assert cli.main(["apply", "--job", "reed:1", "--route", "fake"]) == 0
    assert calls["dry_run"][0] == ([("reed", "1")],) and calls["dry_run"][1]["route"] == "fake"


def test_a_job_id_without_a_colon_is_refused_with_a_hint(calls):
    assert cli.main(["apply", "--job", "reed1234"]) == 1
    assert "dry_run" not in calls


def test_a_failed_run_exits_one_and_a_run_that_needs_review_does_not(monkeypatch):
    monkeypatch.setattr(apply_manager, "dry_run", lambda *a, **k: [_run("failed", "boom")])
    assert cli.main(["apply"]) == 1
    monkeypatch.setattr(apply_manager, "dry_run", lambda *a, **k: [_run("needs_review")])
    assert cli.main(["apply"]) == 0


def test_the_run_table_shows_status_counts_and_the_blank_questions(monkeypatch, capsys):
    from jobbot.contracts import FormQuestion

    run = ApplicationRun(("reed", "1"), "fake", "needs_review", unresolved=[FormQuestion("c", "Security clearance", "text", [], True)])
    monkeypatch.setattr(apply_manager, "dry_run", lambda *a, **k: [run])
    assert cli.main(["apply"]) == 0
    out = capsys.readouterr().out
    assert "reed:1" in out and "needs_review" in out and "blank: Security clearance" in out


def test_check_routes_prints_the_table_and_exits_one_on_a_fail(monkeypatch, capsys):
    rows = [
        apply_manager.RouteCheck("alpha", "reed:1", 4, 4, 0, "data/applications/reed-1/form.png", "PASS", "form opened"),
        apply_manager.RouteCheck("beta", "-", 0, 0, 0, "-", "FAIL", "no shortlisted job"),
    ]
    monkeypatch.setattr(apply_manager, "check_routes", lambda: rows)
    assert cli.main(["apply", "--check-routes"]) == 1
    out = capsys.readouterr().out
    assert "route | job | questions | answered | unresolved | screenshot | result" in out
    assert "alpha | reed:1 | 4 | 4 | 0 | data/applications/reed-1/form.png | PASS | form opened" in out
    assert "beta | - | 0 | 0 | 0 | - | FAIL | no shortlisted job" in out


def test_check_routes_passes_exit_zero_and_with_no_routes_says_so(monkeypatch, capsys):
    monkeypatch.setattr(apply_manager, "check_routes", lambda: [])
    assert cli.main(["apply", "--check-routes"]) == 0
    assert "no route adapters are registered" in capsys.readouterr().out


def test_check_routes_refuses_to_be_combined_with_a_submit(calls):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["apply", "--check-routes", "--submit"])
    assert exit_info.value.code == 2 and "check_routes" not in calls


def test_login_runs_the_route_step_and_stands_alone(calls):
    assert cli.main(["apply", "--login", "alpha"]) == 0
    assert calls["login"][0] == ("alpha",)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["apply", "--login", "alpha", "--submit"])
    assert exit_info.value.code == 2


def test_a_login_without_a_step_is_a_failure(monkeypatch):
    def refuse(name):
        raise JobBotError(f"route {name!r} has no login step")

    monkeypatch.setattr(apply_manager, "login", refuse)
    assert cli.main(["apply", "--login", "beta"]) == 1
