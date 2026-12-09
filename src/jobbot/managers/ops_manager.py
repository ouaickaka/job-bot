"""Manager: operational records. Small on purpose: it stores what a pipeline run did, nothing else."""

from __future__ import annotations

from typing import Any

from jobbot.resource_access import report_access


def record_run(report: dict[str, Any]) -> None:
    """Keep the last run's timings and failures for pipeline_status (data/last_run.json)."""
    report_access.write_run_status(report)
