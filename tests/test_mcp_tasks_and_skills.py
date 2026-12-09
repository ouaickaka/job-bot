"""MCP tasks (jobs_run as a long task), progress for clients without tasks, and the skills extension. Offline.

Runs use fake steps that wait on events, so the tests can read the status between steps. A real search is never started.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Any

import anyio
import pytest
from mcp_types import CallToolRequest, CallToolRequestParams
from pydantic import TypeAdapter

from jobbot.clients import mcp_extensions, mcp_runs, mcp_server
from tests.mcp_support import connect, connect_modern, fake_steps, message_text, raw, seed

SKILL_NAMES = {"jobs-daily-review", "jobs-triage-replies", "jobs-interview-prep", "jobs-truthful-tailoring"}


@pytest.fixture(autouse=True)
def no_leftover_runs():
    yield
    assert mcp_runs.active() is None, "a test left a run going"


async def wait_until(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the condition")
        await anyio.sleep(0.02)


async def poll(session, task_id: str) -> dict[str, Any]:
    return await raw(session, "tasks/get", {"taskId": task_id})


async def call_raw(session, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """tools/call without the typed result model, so a CreateTaskResult comes back as it was sent."""
    request = CallToolRequest(params=CallToolRequestParams(name=name, arguments=arguments))
    return await session.send_request(request, TypeAdapter(dict[str, Any]))


# ---------------------------------------------------------------- skills


def test_skills_are_listed_with_manifests_and_their_bytes_match_the_digests(data_dir):
    async def scenario():
        async with connect_modern(mcp_server.mcp) as client:
            listing = await raw(client.session, "skills/list", {})
            assert listing["resultType"] == "complete" and listing["cacheScope"] == "public"
            names = {entry["frontmatter"]["name"] for entry in listing["skills"]}
            assert names == SKILL_NAMES
            for entry in listing["skills"]:
                resource = await client.session.read_resource(entry["uri"])
                text = resource.contents[0].text
                assert resource.contents[0].mime_type == "text/markdown"
                manifest = entry["resources"][0]
                assert manifest["uri"] == entry["uri"]
                assert manifest["digest"] == "sha256:" + hashlib.sha256(text.encode()).hexdigest()
                assert manifest["size"] == len(text.encode())

    anyio.run(scenario)


def test_a_skill_loads_by_uri_and_an_unknown_one_is_refused(data_dir):
    async def scenario():
        async with connect_modern(mcp_server.mcp) as client:
            got = await raw(client.session, "skills/get", {"uri": "skill://jobs-interview-prep/SKILL.md"})
            assert got["skill"]["frontmatter"]["name"] == "jobs-interview-prep"
            with pytest.raises(Exception, match="unknown skill"):
                await raw(client.session, "skills/get", {"uri": "skill://nope/SKILL.md"})

    anyio.run(scenario)


def test_skills_are_readable_as_resources_for_clients_on_older_protocols(data_dir):
    async def scenario(session):
        listed = {str(r.uri) for r in (await session.list_resources()).resources}
        assert {f"skill://{name}/SKILL.md" for name in SKILL_NAMES} <= listed
        body = await session.read_resource("skill://jobs-truthful-tailoring/SKILL.md")
        assert body.contents[0].text.startswith("---\nname: jobs-truthful-tailoring\n")

    async def main():
        async with connect(mcp_server.mcp) as session:
            await scenario(session)

    anyio.run(main)


def test_every_skill_meets_the_agent_skill_rules():
    skills = mcp_extensions.load_skills()
    assert {s.name for s in skills} == SKILL_NAMES
    for skill in skills:
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill.name) and len(skill.name) <= 64
        description = skill.frontmatter["description"]
        assert 60 < len(description) <= 1024
        assert re.search(r"\b(Use when|use when)\b", description), f"{skill.name}: the description must say when to use it"
        body = skill.files[0].text
        assert len(body.splitlines()) <= 60, f"{skill.name} body is long; move detail to a referenced file"
        assert not re.search(r"\b(IMPORTANT|MUST|CRITICAL|ALWAYS|NEVER|DO NOT|REQUIRED)\b", body)


def test_a_skill_with_a_bad_name_is_refused_when_loaded(tmp_path):
    folder = tmp_path / "Bad_Name"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: Bad_Name\ndescription: x\n---\nbody\n")
    with pytest.raises(ValueError, match="name must equal the folder name"):
        mcp_extensions.load_skills(tmp_path)


# ---------------------------------------------------------------- tasks


def test_a_task_goes_from_handle_to_progress_to_result(store, data_dir, monkeypatch):
    seed(store, data_dir)
    gates = {"discover": threading.Event(), "screen": threading.Event()}
    fake_steps(monkeypatch, gates=gates)

    async def scenario():
        async with connect_modern(mcp_server.mcp, elicitation="accept") as client:
            handle = await call_raw(client.session, "jobs_run", {"task": "search", "confirm": True})
            assert handle["resultType"] == "task" and handle["status"] == "working"
            task_id = handle["taskId"]
            assert handle["ttlMs"] == 3_600_000 and handle["pollIntervalMs"] == 2_000

            await wait_until(lambda: "step 1 of 2: discover" in mcp_runs.get(task_id).status_message)
            polled = await poll(client.session, task_id)
            assert polled["resultType"] == "complete" and polled["status"] == "working"
            assert "step 1 of 2" in polled["statusMessage"]

            gates["discover"].set()
            await wait_until(lambda: "step 2 of 2" in mcp_runs.get(task_id).status_message)
            gates["screen"].set()
            await wait_until(lambda: mcp_runs.get(task_id).status == "completed")

            final = await poll(client.session, task_id)
            assert final["status"] == "completed"
            assert final["result"]["structuredContent"]["task"] == "search"
            assert final["result"]["isError"] is False
            assert "discover" in final["result"]["structuredContent"]["timings_s"]

    anyio.run(scenario)


def test_a_second_search_while_one_runs_returns_the_running_task(store, data_dir, monkeypatch):
    seed(store, data_dir)
    gate = threading.Event()
    fake_steps(monkeypatch, gates={"discover": gate})

    async def scenario():
        async with connect_modern(mcp_server.mcp, elicitation="accept") as client:
            first = await call_raw(client.session, "jobs_run", {"task": "search", "confirm": True})
            await wait_until(lambda: mcp_runs.get(first["taskId"]).status_message.startswith("step 1"))
            second = await call_raw(client.session, "jobs_run", {"task": "search", "confirm": True})
            assert second["resultType"] == "task" and second["taskId"] == first["taskId"]
            gate.set()
            await wait_until(lambda: mcp_runs.get(first["taskId"]).status == "completed")

    anyio.run(scenario)


def test_a_synchronous_client_is_refused_while_a_run_is_going(store, data_dir, monkeypatch):
    seed(store, data_dir)
    fake_steps(monkeypatch)
    gate = threading.Event()
    started = mcp_runs.start("search", lambda: [("discover", lambda: gate.wait(10))])  # a run already holds the lock

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="accept") as client:
            result = await client.call_tool("jobs_run", {"task": "search", "confirm": True})
            assert result.is_error and "already in progress" in message_text(result)
            assert "task" in message_text(result) and started.task_id in message_text(result)

    try:
        anyio.run(scenario)
    finally:
        gate.set()
        started.finished.wait(10)


def test_cancel_stops_the_run_after_the_step_in_progress(store, data_dir, monkeypatch):
    seed(store, data_dir)
    gate = threading.Event()
    calls = fake_steps(monkeypatch, gates={"discover": gate}, names=("discover", "screen", "ats"))

    async def scenario():
        async with connect_modern(mcp_server.mcp, elicitation="accept") as client:
            handle = await call_raw(client.session, "jobs_run", {"task": "search", "confirm": True})
            await wait_until(lambda: mcp_runs.get(handle["taskId"]).status_message.startswith("step 1"))
            await raw(client.session, "tasks/cancel", {"taskId": handle["taskId"]})
            gate.set()
            await wait_until(lambda: mcp_runs.get(handle["taskId"]).status in ("cancelled", "completed"))
            final = await poll(client.session, handle["taskId"])
            assert final["status"] == "cancelled"
            assert calls == ["discover"]  # screen and ats never started

    anyio.run(scenario)


def test_a_failed_run_is_reported_as_a_failed_task(store, data_dir, monkeypatch):
    seed(store, data_dir)
    fake_steps(monkeypatch, fail="search could not start: source list is empty")

    async def scenario():
        async with connect_modern(mcp_server.mcp, elicitation="accept") as client:
            handle = await call_raw(client.session, "jobs_run", {"task": "search", "confirm": True})
            await wait_until(lambda: mcp_runs.get(handle["taskId"]).status == "failed")
            final = await poll(client.session, handle["taskId"])
            assert final["status"] == "failed"
            assert "source list is empty" in final["error"]["message"]

    anyio.run(scenario)


def test_an_unknown_task_id_is_refused_with_a_plain_message(data_dir):
    async def scenario():
        async with connect_modern(mcp_server.mcp) as client:
            with pytest.raises(Exception, match="no task with taskId"):
                await poll(client.session, "00000000-0000-0000-0000-000000000000")

    anyio.run(scenario)


def test_a_client_that_did_not_declare_tasks_gets_a_plain_result_not_a_handle(store, data_dir, monkeypatch):
    seed(store, data_dir)
    fake_steps(monkeypatch)

    async def scenario():
        async with connect_modern(mcp_server.mcp, tasks=False, elicitation="accept") as client:
            result = await client.call_tool("jobs_run", {"task": "search", "confirm": True})
            assert result.is_error is False
            assert result.structured_content["task"] == "search"
            assert "resultType" not in result.structured_content

    anyio.run(scenario)


# ---------------------------------------------------------------- synchronous fallback with progress


def test_a_client_without_tasks_gets_progress_notifications_and_the_result(store, data_dir, monkeypatch):
    seed(store, data_dir)
    fake_steps(monkeypatch, delay=0.7)  # long enough for at least one poll to see step 1
    progress: list[tuple[float, float | None, str | None]] = []

    async def record(done, total, message):
        progress.append((done, total, message))

    async def main():
        async with connect(mcp_server.mcp) as session:
            result = await session.call_tool("jobs_run", {"task": "search", "confirm": True}, progress_callback=record)
            assert result.is_error is False
            assert result.structured_content["task"] == "search" and result.structured_content["ok"] is True

    anyio.run(main)
    assert progress, "no progress notification arrived"
    assert any("step 1 of 2" in (message or "") and total == 2 for _done, total, message in progress)
