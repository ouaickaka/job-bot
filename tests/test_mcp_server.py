"""MCP server tests: the real server, an in-memory client, and a seeded temporary database. Offline."""

from __future__ import annotations

import re

import anyio
import pytest

from jobbot.clients import mcp_server
from jobbot.utilities import config
from tests.mcp_support import connect, fake_tailoring, message_text, payload, seed, tree_digest

EXPECTED_TOOLS = {
    "jobs_search",
    "jobs_get",
    "jobs_today",
    "jobs_applications",
    "jobs_insights",
    "jobs_tailor_cv",
    "jobs_run",
    "jobs_record",
    "jobs_report_problem",
}
READ_TOOLS = {"jobs_search", "jobs_get", "jobs_today", "jobs_applications", "jobs_insights"}


def run_scenario(scenario):
    async def main():
        async with connect(mcp_server.mcp) as session:
            await scenario(session)

    anyio.run(main)


def test_nine_tools_with_output_schemas_and_accurate_annotations(data_dir):
    tools = {t.name: t for t in anyio.run(mcp_server.mcp.list_tools)}
    assert set(tools) == EXPECTED_TOOLS
    for name, tool in tools.items():
        assert tool.output_schema, f"{name} has no output schema"
        assert tool.annotations is not None
        if name in READ_TOOLS:
            assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is False
    assert tools["jobs_tailor_cv"].annotations.read_only_hint is False
    assert tools["jobs_tailor_cv"].annotations.idempotent_hint is True
    assert tools["jobs_run"].annotations.open_world_hint is True
    assert tools["jobs_run"].annotations.destructive_hint is False
    assert tools["jobs_record"].annotations.idempotent_hint is True


def test_tool_names_are_snake_case_and_prefixed_for_shell_and_mcpfs():
    tools = anyio.run(mcp_server.mcp.list_tools)
    for tool in tools:
        assert re.fullmatch(r"jobs_[a-z]+(_[a-z]+)*", tool.name), tool.name
        assert tool.description and len(tool.description) > 150  # descriptions say when to use, when not, and an example


def test_search_pages_ranked_summaries_with_stable_ids(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        first = payload(await session.call_tool("jobs_search", {"limit": 1}))
        assert first["total_matching"] == 2
        assert first["jobs"][0]["job_id"] == "adzuna:1"  # highest score first
        second = payload(await session.call_tool("jobs_search", {"limit": 1, "cursor": first["next_cursor"]}))
        assert second["jobs"][0]["job_id"] == "reed:2"
        assert second["next_cursor"] is None

    run_scenario(scenario)


def test_get_concise_truncates_with_a_hint_and_detailed_adds_screening(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        concise = payload(await session.call_tool("jobs_get", {"job_id": "adzuna:1"}))
        assert concise["advert_truncated"] is True
        assert "response_format='detailed'" in concise["hint"]
        assert "screening" not in concise
        detailed = payload(await session.call_tool("jobs_get", {"job_id": "adzuna:1", "response_format": "detailed"}))
        assert detailed["screening"]["final_score"] == 110
        assert detailed["match"]["gaps"] == ["kubernetes"]
        assert detailed["cv_pdf"] == "cvs/Acme_Lead_AI_Engineer.pdf"  # relative to data/, never an absolute path
        assert detailed["untrusted_fields"] == ["advert_text"]

    run_scenario(scenario)


def test_contact_details_are_redacted_from_every_output(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        detailed = payload(await session.call_tool("jobs_get", {"job_id": "adzuna:1", "response_format": "detailed"}))
        text = detailed["advert_text"]
        assert "hr@acme.test" not in text and "07700 900123" not in text
        assert "[redacted]" in text
        reply = payload(await session.call_tool("jobs_today", {"date": "2026-05-10"}))["replies_needing_action"][0]
        assert "hr@acme.test" not in str(reply)

    run_scenario(scenario)


def test_today_lists_the_pick_and_the_reply_that_needs_action(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        today = payload(await session.call_tool("jobs_today", {"date": "2026-05-10"}))
        assert [p["job_id"] for p in today["picks"]] == ["adzuna:1"]
        reply = today["replies_needing_action"][0]
        assert reply["kind"] == "interview" and reply["interview_when"] == "2026-05-12 10:00 Europe/London"
        assert reply["untrusted_fields"] == ["subject"]

    run_scenario(scenario)


def test_applications_filter_by_status(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        planned = payload(await session.call_tool("jobs_applications", {"status": "planned"}))
        assert [a["job_id"] for a in planned["applications"]] == ["adzuna:1"]
        applied = payload(await session.call_tool("jobs_applications", {"status": "applied"}))
        assert applied["applications"] == []

    run_scenario(scenario)


def test_insights_cover_every_topic(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        salary = payload(await session.call_tool("jobs_insights", {"topic": "salary_evidence"}))
        assert salary["summary"]["highest_gbp"] == 95000.0
        gaps = payload(await session.call_tool("jobs_insights", {"topic": "gaps"}))
        assert gaps["items"][0]["term"] == "kubernetes"
        assert "Never claim" in gaps["summary"]["note"]
        learning = payload(await session.call_tool("jobs_insights", {"topic": "learning"}))
        assert learning["items"] and learning["items"][0]["arm"]
        pipeline = payload(await session.call_tool("jobs_insights", {"topic": "pipeline"}))
        assert pipeline["summary"]["counts"]["jobs"] == 3

    run_scenario(scenario)


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("jobs_search", {"limit": 500}, "limit must be"),
        ("jobs_get", {"job_id": "bogus"}, "jobs_search"),
        ("jobs_get", {"job_id": "adzuna:999"}, "no job with id"),
        ("jobs_applications", {"status": "nope"}, "Input should be"),
        ("jobs_insights", {"topic": "rumours"}, "Input should be"),
        ("jobs_run", {"task": "search", "sources": "nope"}, "unknown source"),
        ("jobs_record", {"job_id": "adzuna:1", "action": "applied", "value": "next tuesday"}, "must be a date like 2026-05-01"),
        ("jobs_record", {"job_id": "adzuna:1", "action": "outcome", "value": "maybe"}, "success' or 'failure"),
    ],
)
def test_bad_arguments_return_actionable_errors(store, data_dir, tool, arguments, expected):
    seed(store, data_dir)

    async def scenario(session):
        result = await session.call_tool(tool, arguments)
        assert result.is_error is True
        assert expected in message_text(result)
        assert "Traceback" not in message_text(result)

    run_scenario(scenario)


def test_read_only_tools_never_change_the_database(store, data_dir):
    seed(store, data_dir)
    database = config.DATA_DIR / "jobs.db"
    before = tree_digest(database)

    async def scenario(session):
        await session.call_tool("jobs_search", {})
        await session.call_tool("jobs_get", {"job_id": "adzuna:1", "response_format": "detailed"})
        await session.call_tool("jobs_today", {"date": "2026-05-10"})
        await session.call_tool("jobs_applications", {})
        for topic in ("salary_evidence", "gaps", "learning", "pipeline"):
            await session.call_tool("jobs_insights", {"topic": topic})

    run_scenario(scenario)
    assert tree_digest(database) == before


def test_reports_and_cv_resources_read_as_markdown(store, data_dir):
    seed(store, data_dir)
    (data_dir / "today.md").write_text("# Today\n\n1 picked\n")

    async def scenario(session):
        report = await session.read_resource("jobbot://reports/today")
        assert report.contents[0].mime_type == "text/markdown"
        assert "1 picked" in report.contents[0].text
        tailored = await session.read_resource("jobbot://cv/tailored/adzuna:1")
        assert "Kaka Patel" in tailored.contents[0].text
        base = await session.read_resource("jobbot://cv/base")
        assert base.contents[0].mime_type == "text/markdown"

    run_scenario(scenario)


def test_prompts_are_listed_and_interview_prep_refuses_a_malformed_id(data_dir):
    async def scenario(session):
        names = {p.name for p in (await session.list_prompts()).prompts}
        assert {"daily_review", "interview_prep"} <= names
        ok = await session.get_prompt("interview_prep", {"job_id": "adzuna:1"})
        assert "adzuna:1" in ok.messages[0].content.text
        malformed = await session.get_prompt("interview_prep", {"job_id": "nope"})
        assert "jobs_search" in malformed.messages[0].content.text  # the host is told how to recover

    run_scenario(scenario)


def test_tailor_cv_returns_the_markdown_and_writes_only_under_data(store, data_dir, monkeypatch):
    seed(store, data_dir)
    fake_tailoring(monkeypatch, data_dir)

    async def scenario(session):
        result = payload(await session.call_tool("jobs_tailor_cv", {"job_id": "reed:2"}))
        assert result["job_id"] == "reed:2"
        assert result["ats_after"] >= result["ats_before"]
        assert "Experience" in result["cv_markdown"] or "Head of AI" in result["cv_markdown"]
        assert not result["cv_pdf"].startswith("/")

    run_scenario(scenario)


def test_run_pick_records_a_summary_and_refuses_a_concurrent_run(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        report = payload(await session.call_tool("jobs_run", {"task": "pick"}))
        assert report["task"] == "pick" and report["ok"] is True
        assert set(report["timings_s"]) == {"outcomes", "pick", "learning"}
        assert (data_dir / "last_run.json").exists()

        assert mcp_server.RUN_LOCK.acquire(blocking=False)
        try:
            busy = await session.call_tool("jobs_run", {"task": "pick"})
            assert busy.is_error and "already in progress" in message_text(busy)
        finally:
            mcp_server.RUN_LOCK.release()

    run_scenario(scenario)


def test_record_applied_then_outcome_are_idempotent(store, data_dir):
    seed(store, data_dir)

    async def scenario(session):
        for _ in range(2):
            result = payload(await session.call_tool("jobs_record", {"job_id": "reed:2", "action": "applied", "value": "2026-05-10"}))
            assert result["recorded"] is True
        applied = payload(await session.call_tool("jobs_applications", {"status": "applied"}))
        assert [a["job_id"] for a in applied["applications"]] == ["reed:2"]
        await session.call_tool("jobs_record", {"job_id": "reed:2", "action": "outcome", "value": "success", "confirm": True})
        outcomes = payload(await session.call_tool("jobs_applications", {"status": "success"}))
        assert [a["job_id"] for a in outcomes["applications"]] == ["reed:2"]

    run_scenario(scenario)


def test_the_server_negotiates_a_supported_protocol_version(data_dir):
    supported = {"2025-06-18", "2025-11-25", "2026-07-28"}

    async def scenario(session):
        assert session.negotiated.protocol_version in supported

    run_scenario(scenario)


def test_bearer_gate_rejects_missing_or_wrong_tokens():
    from jobbot.clients.mcp_server import BearerGate

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def status_for(headers):
        messages = []
        scope = {"type": "http", "headers": headers, "method": "POST", "path": "/mcp", "query_string": b""}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await BearerGate(inner, "s3cret")(scope, receive, send)
        return messages[0]["status"]

    async def main():
        assert await status_for([]) == 401
        assert await status_for([(b"authorization", b"Bearer wrong")]) == 401
        assert await status_for([(b"authorization", b"Bearer s3cret")]) == 200

    anyio.run(main)
