"""Evaluation of the MCP tool surface against realistic tasks. Offline, in-memory, seeded.

For each task we check three things: the host can pick the right tool from its name and description alone, the
arguments we would send are valid and return results, and the output stays inside the size budget (about 4,000 tokens,
roughly 16,000 characters). A separate group checks that bad arguments produce actionable errors.
"""

from __future__ import annotations

import json

import anyio
import pytest

from jobbot.clients import mcp_server
from tests.mcp_support import connect, fake_tailoring, message_text, payload, seed

CHAR_BUDGET = 16_000
TASKS = [
    # (request as a user would phrase it, expected tool, words the host should see in that tool's description, call, args)
    ("find remote lead roles to apply to", "jobs_search", ["remote", "lead"], "jobs_search", {"work": "remote", "query": "Lead"}),
    ("what salary figures have recruiters mentioned", "jobs_insights", ["salary", "recruiters"], "jobs_insights",
        {"topic": "salary_evidence"},
    ),
    ("what did I apply to and what came back", "jobs_applications", ["applications", "outcomes"], "jobs_applications", {}),
    ("what should I do today", "jobs_today", ["daily review", "today"], "jobs_today", {"date": "2026-05-10"}),
    ("which skills do the adverts want that I don't have", "jobs_insights", ["skills", "gaps"], "jobs_insights", {"topic": "gaps"}),
    ("tailor my CV for the top pick", "jobs_tailor_cv", ["tailored", "CV"], "jobs_tailor_cv", {"job_id": "adzuna:1"}),
    (
        "show me the full advert for the Acme job",
        "jobs_get",
        ["advert", "detailed"],
        "jobs_get",
        {"job_id": "adzuna:1", "response_format": "detailed"},
    ),
    (
        "I applied to reed:2 on 10 May",
        "jobs_record",
        ["applied", "Idempotent"],
        "jobs_record",
        {"job_id": "reed:2", "action": "applied", "value": "2026-05-10"},
    ),
    ("refresh the data, just the planning step", "jobs_run", ["refresh", "pick"], "jobs_run", {"task": "pick"}),
    (
        "how is the pipeline doing and when did it last run",
        "jobs_insights",
        ["pipeline", "last run"],
        "jobs_insights",
        {"topic": "pipeline"},
    ),
]  # fmt: skip


def _run(scenario, store, data_dir, monkeypatch=None):
    if monkeypatch is not None:
        fake_tailoring(monkeypatch, data_dir)
    seed(store, data_dir)

    async def main():
        async with connect(mcp_server.mcp) as session:
            await scenario(session)

    anyio.run(main)


@pytest.mark.parametrize(("request_text", "expected", "words", "call", "arguments"), TASKS, ids=[t[0][:40] for t in TASKS])
def test_the_host_can_pick_the_right_tool_from_its_description(request_text, expected, words, call, arguments):
    tools = {t.name: t for t in anyio.run(mcp_server.mcp.list_tools)}
    for word in words:
        assert word.lower() in tools[expected].description.lower(), f"{expected} should mention {word!r}"
    hits = {name: sum(1 for word in words if word.lower() in tools[name].description.lower()) for name in tools}
    best_other = max(count for name, count in hits.items() if name != expected)
    assert hits[expected] > best_other, f"{expected} has {hits[expected]} keyword hits; another tool has {best_other}"


@pytest.mark.parametrize(("request_text", "expected", "words", "call", "arguments"), TASKS, ids=[t[0][:40] for t in TASKS])
def test_the_arguments_work_and_the_output_stays_within_budget(
    store, data_dir, monkeypatch, request_text, expected, words, call, arguments
):
    async def scenario(session):
        result = await session.call_tool(call, arguments)
        assert result.is_error is False, message_text(result)
        serialised = json.dumps(payload(result) or {}, ensure_ascii=False)
        assert len(serialised) <= CHAR_BUDGET, f"{call} returned {len(serialised)} characters"

    _run(scenario, store, data_dir, monkeypatch)


@pytest.mark.parametrize(
    ("call", "arguments", "must_say"),
    [
        ("jobs_search", {"limit": 500}, "from 1 to 50"),
        ("jobs_get", {"job_id": "acme"}, "jobs_search"),
        ("jobs_applications", {"status": "waiting"}, "Input should be"),
        ("jobs_run", {"task": "rebuild"}, "Input should be"),
        ("jobs_record", {"job_id": "reed:2", "action": "submit"}, "Input should be"),
    ],
)
def test_bad_inputs_get_an_error_that_says_how_to_fix_it(store, data_dir, call, arguments, must_say):
    async def scenario(session):
        result = await session.call_tool(call, arguments)
        assert result.is_error is True
        assert must_say in message_text(result)

    _run(scenario, store, data_dir)
