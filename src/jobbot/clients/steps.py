"""Client-side sequencing of manager use cases, shared by the CLI and the MCP server.

Managers never call each other; the order of use cases lives here. A failing step is recorded and the next one still runs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from jobbot.contracts import JobBotError
from jobbot.managers import ops_manager, search_manager, tracking_manager
from jobbot.utilities.logging import timed

log = logging.getLogger("jobbot.steps")
Step = tuple[str, Callable[[], object]]


@dataclass
class RunReport:
    name: str
    started_at: str
    timings: dict[str, float] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return not self.failures

    def as_dict(self) -> dict[str, Any]:
        return {
            "task": self.name,
            "started_at": self.started_at,
            "ok": self.ok,
            "cancelled": self.cancelled,
            "timings_s": {k: round(v, 2) for k, v in self.timings.items()},
            "failures": self.failures,
        }


def run_steps(
    name: str,
    steps: list[Step],
    *,
    on_step: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> RunReport:
    """Run the steps in order. on_step(index, total, step_name) is called before each step, for progress. should_stop is
    checked between steps, so a cancel takes effect after the step in progress finishes."""
    report = RunReport(name=name, started_at=datetime.now(UTC).isoformat(timespec="seconds"))
    for index, (step_name, step) in enumerate(steps, 1):
        if should_stop is not None and should_stop():
            report.cancelled = True
            break
        if on_step is not None:
            on_step(index, len(steps), step_name)
        try:
            with timed(step_name, report.timings):
                step()
        except Exception as exc:
            if isinstance(exc, JobBotError):
                report.failures[step_name] = str(exc)
                log.error("step %s failed, continuing: %s", step_name, exc)
            else:
                report.failures[step_name] = f"{type(exc).__name__}: {exc}"
                log.exception("step %s failed, continuing", step_name)
    return report


def search_steps(only: list[str] | None = None) -> list[Step]:
    return [
        ("discover", lambda: search_manager.discover(only)),
        ("screen", lambda: search_manager.screen()),
        # resolve (aggregator apply links) is not a daily step: Adzuna and Jooble put the redirect behind a bot wall, so it
        # resolved 0 of 137 jobs. It stays available as `jobbot resolve`.
        ("ats", lambda: search_manager.tailor()),
        ("pick", lambda: search_manager.pick()),
    ]


def tracking_steps(days: int = 14) -> list[Step]:
    return [
        ("replies", lambda: tracking_manager.ingest_replies(days)),
        ("outcomes", lambda: tracking_manager.refresh_outcomes()),
        ("learning", lambda: tracking_manager.write_learning()),
    ]


def pick_steps(today: str | None = None) -> list[Step]:
    day = today or date.today().isoformat()
    return [
        ("outcomes", lambda: tracking_manager.refresh_outcomes(day)),
        ("pick", lambda: search_manager.pick(day)),
        ("learning", lambda: tracking_manager.write_learning()),
    ]


def daily_steps() -> list[Step]:
    """Search, then tracking. The pick step uses the outcomes the previous tracking run stored."""
    return search_steps() + tracking_steps()


REBUILD_LIMIT = 1_000_000  # rebuild covers every job; the per-run limits exist for live cost control, not for rebuild


def rebuild_steps(layer: str) -> list[Step]:
    """Recompute silver (from bronze) and gold (from silver and the bronze decision cache) with the current rules.

    layer 'bronze': replay postings, adverts and job mail into silver first. layer 'silver': start from silver as it is.
    Both finish with gold. Picks and applications are never rebuilt (picks are a random draw; applications are facts).
    The caller sets the network policy: a rebuild is offline unless decisions are being refreshed.
    """
    steps: list[Step] = []
    if layer == "bronze":
        steps += [
            ("silver", lambda: ops_manager.replay_silver()),
            ("replies", lambda: tracking_manager.replay_replies()),
        ]
    steps += [
        ("screen", lambda: search_manager.screen(REBUILD_LIMIT, rescreen=True)),
        ("ats", lambda: search_manager.tailor(REBUILD_LIMIT, rescreen=True)),
        ("outcomes", lambda: tracking_manager.refresh_outcomes()),
        ("learning", lambda: tracking_manager.write_learning()),
    ]
    return steps
