"""The problem log: the engine redacts and caps the entry; resource access appends it. Offline, under a temporary data folder."""

import json
from datetime import UTC, datetime

import pytest

from jobbot.contracts import JobBotError
from jobbot.engines import disclosure_engine
from jobbot.managers import ops_manager
from jobbot.resource_access import problem_access
from jobbot.utilities import config

NOW = datetime(2026, 5, 10, 9, 30, tzinfo=UTC)


def test_the_engine_redacts_contacts_and_caps_sizes():
    entry = disclosure_engine.problem_entry("x" * 500, f"mail hr@acme.test or {config.OWNER_PHONE}\n" + "y" * 5000, NOW)
    assert len(entry["summary"]) == 200 and len(entry["details"]) == 2000
    assert "hr@acme.test" not in entry["details"] and config.OWNER_PHONE not in entry["details"]
    assert entry["at"] == "2026-05-10T09:30:00+00:00"


def test_the_engine_refuses_an_empty_summary_with_an_actionable_message():
    with pytest.raises(JobBotError, match="summary is empty"):
        disclosure_engine.problem_entry("   ", None, NOW)


def test_the_access_module_appends_one_line_per_entry(data_dir):
    problem_access.append({"at": "t1", "summary": "first", "details": ""})
    problem_access.append({"at": "t2", "summary": "second", "details": ""})
    lines = (data_dir / problem_access.FILE_NAME).read_text().splitlines()
    assert [json.loads(line)["summary"] for line in lines] == ["first", "second"]


def test_record_problem_goes_through_the_engine_and_the_access_module(data_dir):
    receipt = ops_manager.record_problem("reed returned 429", "run at 09:10", now=NOW)
    assert receipt == {"recorded": True, "file": "problems.jsonl", "at": "2026-05-10T09:30:00+00:00"}
    assert json.loads((data_dir / "problems.jsonl").read_text())["details"] == "run at 09:10"
