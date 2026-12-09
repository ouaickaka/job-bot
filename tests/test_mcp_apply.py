"""MCP: jobs_apply. A dry run submits nothing and asks nothing. A submit needs the user's approval of a reviewed dry run,
asked per application; a client that cannot ask gets confirm=true only after the user agreed. Offline: in-memory client,
FakeRoute, a fake model, a temporary warehouse."""

from __future__ import annotations

import anyio
import pytest

from jobbot.clients import mcp_server
from jobbot.engines import selection_engine
from jobbot.managers import apply_manager
from jobbot.utilities import config
from tests.apply_support import FORM, FakeModel, add_job, routes
from tests.fakes import FakeRoute
from tests.mcp_support import connect, connect_modern, message_text, payload


@pytest.fixture
def ready(store, monkeypatch, tmp_path):
    """One route with the standard form, one job on it, a fake model and a base CV that exists."""
    cv = tmp_path / "base-cv.pdf"
    cv.write_bytes(b"%PDF base")
    monkeypatch.setattr(config, "BASE_CV_PDF", cv)
    monkeypatch.setattr(apply_manager, "decision_access", FakeModel())
    fake = routes(monkeypatch, FakeRoute(questions=FORM))[0]
    add_job(store, "100")
    return fake


def test_a_dry_run_through_the_server_fills_the_form_and_submits_nothing(ready):
    async def scenario():
        async with connect(mcp_server.mcp) as session:
            result = await session.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "dry_run"})
            assert result.is_error is False, message_text(result)
            view = payload(result)
            assert view["status"] == "filled" and view["submitted"] is False and view["mode"] == "dry_run"
            assert {answer["source"] for answer in view["answers"]} == {"bank"}
            assert view["screenshot"] == "applications/reed-100/form.png"
            assert view["route"] == "fake" and view["company"] == "Company 100"

    anyio.run(scenario)
    assert ready.submitted == 0 and "submit" not in ready.calls


def test_a_submit_without_a_reviewed_dry_run_is_refused_before_anyone_is_asked(ready):
    questions: list[str] = []

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="accept", questions=questions) as client:
            result = await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit"})
            assert result.is_error is True and "no reviewed dry run" in message_text(result)

    anyio.run(scenario)
    assert questions == [] and ready.submitted == 0


def test_a_client_that_cannot_ask_must_pass_confirm_after_the_dry_run(ready):
    async def scenario():
        async with connect(mcp_server.mcp) as session:
            await session.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "dry_run"})
            refused = await session.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit"})
            assert refused.is_error is True and "confirm=true" in message_text(refused)
            sent = await session.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit", "confirm": True})
            assert sent.is_error is False, message_text(sent)
            view = payload(sent)
            assert view["submitted"] is True and view["status"] == "submitted"
            assert view["evidence"] == "applications/reed-100/evidence.json"

    anyio.run(scenario)
    assert ready.submitted == 1


def test_a_client_that_can_ask_is_asked_and_confirm_true_does_not_skip_the_question(ready):
    questions: list[str] = []

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="decline", questions=questions) as client:
            await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "dry_run"})
            result = await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit", "confirm": True})
            assert result.is_error is True and "declined" in message_text(result)

    anyio.run(scenario)
    assert len(questions) == 1 and ready.submitted == 0


def test_the_question_shows_the_answers_and_the_cv_with_contacts_redacted(ready):
    questions: list[str] = []

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="accept", questions=questions) as client:
            await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "dry_run"})
            result = await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit"})
            assert result.is_error is False, message_text(result)
            assert payload(result)["submitted"] is True

    anyio.run(scenario)
    (question,) = questions
    assert question.startswith("Submit the application to Company 100 for Lead AI Engineer via fake")
    assert "- First name: Kaka (bank)" in question and "- Email: [redacted] (bank)" in question
    assert "ouaickaka@icloud.com" not in question and "07739049134" not in question
    assert "CV: base-cv.pdf" in question and "Blank: 0 question(s)." in question
    assert ready.submitted == 1


def test_a_cap_is_refused_before_the_user_is_asked(ready, monkeypatch):
    monkeypatch.setattr(selection_engine, "DAILY_TOTAL", 0)
    questions: list[str] = []

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="accept", questions=questions) as client:
            await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "dry_run"})
            result = await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit"})
            assert result.is_error is True and "daily cap reached" in message_text(result)

    anyio.run(scenario)
    assert questions == [] and ready.submitted == 0


def test_the_kill_switch_is_refused_before_the_user_is_asked(ready, data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "STOP").write_text("")
    questions: list[str] = []

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="accept", questions=questions) as client:
            await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "dry_run"})
            result = await client.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "submit"})
            assert result.is_error is True and "kill switch" in message_text(result)

    anyio.run(scenario)
    assert questions == [] and ready.submitted == 0


def test_bad_arguments_get_an_actionable_error(ready):
    async def scenario():
        async with connect(mcp_server.mcp) as session:
            wrong_mode = await session.call_tool("jobs_apply", {"job_id": "reed:100", "mode": "send"})
            assert wrong_mode.is_error is True and "Input should be" in message_text(wrong_mode)
            no_colon = await session.call_tool("jobs_apply", {"job_id": "reed100", "mode": "dry_run"})
            assert no_colon.is_error is True and "job_id must look like" in message_text(no_colon)
            unknown = await session.call_tool("jobs_apply", {"job_id": "reed:999", "mode": "dry_run"})
            assert unknown.is_error is True and "no job with id reed:999" in message_text(unknown)

    anyio.run(scenario)
