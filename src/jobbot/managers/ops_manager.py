"""Manager: operational records. Small on purpose: it stores what a pipeline run did, nothing else."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from jobbot.contracts import JobBotError
from jobbot.engines import disclosure_engine
from jobbot.resource_access import report_access
from jobbot.utilities import config

PROBLEM_FILE = "problems.jsonl"
PROBLEM_SUMMARY_CHARS = 200
PROBLEM_DETAILS_CHARS = 2000


def record_run(report: dict[str, Any]) -> None:
    """Keep the last run's timings and failures for pipeline_status (data/last_run.json)."""
    report_access.write_run_status(report)


def record_problem(summary: str, details: str | None = None) -> dict[str, Any]:
    """Append one harness or environment problem to data/problems.jsonl. Logs only: nothing is sent anywhere.

    Contact details are redacted before writing, and the sizes are capped, so a stray paste cannot fill the file.
    """
    text = (summary or "").strip()
    if not text:
        raise JobBotError("summary is empty; say what went wrong in one sentence, for example 'reed returned 429 twice'")
    entry = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": disclosure_engine.redact(text)[:PROBLEM_SUMMARY_CHARS],
        "details": disclosure_engine.redact((details or "").strip())[:PROBLEM_DETAILS_CHARS],
    }
    path = config.DATA_DIR / PROBLEM_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"recorded": True, "file": PROBLEM_FILE, "at": entry["at"]}
