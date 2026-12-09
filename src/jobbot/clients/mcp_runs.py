"""Client: the run registry for pipeline tasks started through MCP (search, tracking, pick).

A run executes the shared steps on a background thread, so the MCP request that started it can return at once. Progress
is the index and name of the step in progress; a cancel takes effect after the current step. Single flight: one run at a
time in this process, guarded by RUN_LOCK. Runs are kept in memory for an hour and are lost on restart, which the task
TTL says.

Wire shapes (CreateTaskResult, tasks/get) belong to clients/mcp_extensions.py. This module holds state only.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from jobbot.clients import steps
from jobbot.contracts import JobBotError
from jobbot.managers import ops_manager

log = logging.getLogger("jobbot.mcp.runs")
TASK_TTL_MS = 3_600_000
POLL_INTERVAL_MS = 2_000
TERMINAL = ("completed", "failed", "cancelled")
RUN_LOCK = threading.Lock()  # single flight: held from start to the end of the run, on its thread
_STATE_LOCK = threading.Lock()
_RUNS: dict[str, Run] = {}
_ACTIVE: Run | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RunBusy(JobBotError):
    """A run is already in progress. `active` is that run, or None when the lock is held outside this module."""

    def __init__(self, active: Run | None) -> None:
        if active is None:
            message = "another run is already in progress; wait for it to finish, then check jobs_insights(topic='pipeline')"
        else:
            message = (
                f"another run is already in progress (task {active.task_id}, {active.name}, {active.status}); "
                "wait for it, or poll tasks/get with that taskId, then check jobs_insights(topic='pipeline')"
            )
        super().__init__(message)
        self.active = active


@dataclass
class Run:
    name: str
    task_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    status: str = "working"
    status_message: str = "queued"
    done_steps: int = 0
    total_steps: int = 0
    result: dict | None = None
    error: str | None = None
    cancel_requested: bool = False
    finished: threading.Event = field(default_factory=threading.Event, repr=False)

    def progress(self, index: int, total: int, step_name: str) -> None:
        self.done_steps, self.total_steps = index - 1, total
        self.status_message = f"step {index} of {total}: {step_name} running"
        self.updated_at = _now()

    def snapshot(self) -> tuple[int, int, str, str]:
        return self.done_steps, self.total_steps, self.status_message, self.status


def get(task_id: str) -> Run:
    with _STATE_LOCK:
        run = _RUNS.get(task_id)
    if run is None:
        raise JobBotError(f"no task with taskId {task_id!r}; tasks last one hour after they start, and a restart clears them")
    return run


def active() -> Run | None:
    return _ACTIVE


def start(name: str, plan: Callable[[], list[steps.Step]]) -> Run:
    """Start a run on a background thread. Raises RunBusy when another run holds the lock."""
    global _ACTIVE
    if not RUN_LOCK.acquire(blocking=False):
        raise RunBusy(_ACTIVE)
    run = Run(name=name)
    try:
        with _STATE_LOCK:
            _prune()
            _RUNS[run.task_id] = run
            _ACTIVE = run
        thread = threading.Thread(target=_execute, args=(run, plan), name=f"jobbot-{name}-{run.task_id[:8]}", daemon=True)
        thread.start()
    except BaseException:
        with _STATE_LOCK:
            _ACTIVE = None
        RUN_LOCK.release()
        raise
    return run


def cancel(task_id: str) -> None:
    """Ask a run to stop after its current step. Cooperative: a finished run is left as it is."""
    run = get(task_id)
    if run.status in TERMINAL:
        return
    run.cancel_requested = True
    run.status_message = "cancel requested; stops after the current step"
    run.updated_at = _now()


def _execute(run: Run, plan: Callable[[], list[steps.Step]]) -> None:
    global _ACTIVE
    try:
        report = steps.run_steps(
            run.name,
            plan(),
            on_step=run.progress,
            should_stop=lambda: run.cancel_requested,
        ).as_dict()
        ops_manager.record_run(report)
        run.result = report
        run.status = "cancelled" if report["cancelled"] else "completed"
        run.status_message = "cancelled before the next step" if report["cancelled"] else "finished"
    except JobBotError as exc:
        run.status, run.error = "failed", str(exc)
    except Exception:
        log.exception("run %s failed", run.name)
        run.status, run.error = "failed", "the run failed inside the server; see the server log"
    finally:
        run.updated_at = _now()
        with _STATE_LOCK:
            _ACTIVE = None
        RUN_LOCK.release()
        run.finished.set()


def _prune() -> None:
    """Forget finished runs past their TTL. Called with _STATE_LOCK held."""
    cutoff = datetime.now(UTC).timestamp() - TASK_TTL_MS / 1000
    for task_id, run in list(_RUNS.items()):
        if run.status in TERMINAL and datetime.fromisoformat(run.updated_at).timestamp() < cutoff:
            del _RUNS[task_id]
