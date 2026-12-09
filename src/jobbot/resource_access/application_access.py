"""ResourceAccess: the apply step's route adapters and its files. Nothing here imports a browser.

A route is one way to reach an application form (an employer's ATS page, a job board's form). Each route is an object that
follows RouteAdapter below. select_route() returns the route for an advert, or None: the advert is then applied to by hand
(status 'manual'). Browser-driven routes belong in resource_access/applications/, the only package allowed to import
playwright. The routes are registered by resource_access/applications/ when the apply manager is imported.

Files, one folder per job: data/applications/<source>-<ext_id>/
  run.json         the latest run (questions, answers with their sources, status, fingerprint). bronze keeps every run.
  submitting.json  written before the submit click and removed once the result is recorded. While it exists the job is
                   never submitted again: a crash mid-submit leaves it, so a person checks the employer's site first.
  evidence.json    what the route returned after a submit
  *.png            screenshots
The kill switch is data/STOP: while it exists nothing is submitted.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

from jobbot.contracts import Answer, FormQuestion, JobBotError, StoredJob
from jobbot.resource_access import raw_store
from jobbot.utilities import config

APPLICATION_KIND = "application"  # bronze kind: one payload per run record
RUN_FILE = "run.json"
SUBMITTING_FILE = "submitting.json"
EVIDENCE_FILE = "evidence.json"


class RouteAdapter(Protocol):
    """What the apply manager needs from one route, called in this order: open, read_questions, fill, screenshot,
    submit (only after the manager approves it), close. close always runs, even after an error.

    Optional attributes: `apply_types` (a tuple of apply_type values this route accepts; empty or missing means any) and
    `login()` (the step behind `jobbot apply --login ROUTE`).
    """

    name: str

    def detect(self, url: str) -> bool: ...
    def open(self, job: StoredJob) -> None: ...
    def read_questions(self) -> list[FormQuestion]: ...
    def fill(self, answers: list[Answer], cv_path: Path | None) -> list[FormQuestion]: ...  # the questions it could not fill
    def screenshot(self, path: Path) -> None: ...
    def submit_button_found(self) -> bool: ...
    def submit(self) -> dict[str, Any]: ...
    def close(self) -> None: ...


# The registry. Tests replace this list; select_route reads it at call time.
ROUTES: list[RouteAdapter] = []


def register(adapter: RouteAdapter) -> None:
    ROUTES.append(adapter)


def routes() -> list[RouteAdapter]:
    return list(ROUTES)


def route_named(name: str) -> RouteAdapter:
    for route in ROUTES:
        if route.name == name:
            return route
    known = ", ".join(route.name for route in ROUTES) or "none"
    raise JobBotError(f"no route named {name!r}; registered routes: {known}")


def select_route(url: str | None, apply_type: str | None) -> RouteAdapter | None:
    """The first registered route that accepts this advert, or None (apply by hand).

    A route accepts an advert when its detect(url) is true and, if it names apply_types, the advert's apply_type is one of them.
    """
    if not url:
        return None
    for route in ROUTES:
        accepted = getattr(route, "apply_types", ())
        if accepted and apply_type not in accepted:
            continue
        if route.detect(url):
            return route
    return None


# --- per-job files ---------------------------------------------------------------------------------


def folder_name(job_key: tuple[str, str]) -> str:
    """A file-system-safe name for one job: source and ext_id, anything else replaced."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", f"{job_key[0]}-{job_key[1]}")


def _folder(job_key: tuple[str, str]) -> Path:
    return config.applications_dir() / folder_name(job_key)


def folder_for(job_key: tuple[str, str]) -> Path:
    folder = _folder(job_key)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def screenshot_path(job_key: tuple[str, str], name: str) -> Path:
    return folder_for(job_key) / name


def write_run(job_key: tuple[str, str], record: dict[str, Any], *, source: str) -> Path:
    """Save the latest run for this job and keep every run in bronze. `source` is the route name (or 'manual')."""
    folder = folder_for(job_key)
    path = folder / RUN_FILE
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False, default=str) + "\n")
    raw_store.record(
        APPLICATION_KIND,
        source,
        raw_store.canonical_json(record),
        ext="json",
        query={"job": folder_name(job_key), "mode": record["mode"], "at": record["at"]},
    )
    return path


def read_run(job_key: tuple[str, str]) -> dict[str, Any] | None:
    path = _folder(job_key) / RUN_FILE
    return json.loads(path.read_text()) if path.exists() else None


def write_submitting(job_key: tuple[str, str], record: dict[str, Any]) -> None:
    (folder_for(job_key) / SUBMITTING_FILE).write_text(json.dumps(record, indent=2, ensure_ascii=False, default=str) + "\n")


def submission_in_progress(job_key: tuple[str, str]) -> bool:
    return (_folder(job_key) / SUBMITTING_FILE).exists()


def clear_submitting(job_key: tuple[str, str]) -> None:
    (_folder(job_key) / SUBMITTING_FILE).unlink(missing_ok=True)


def write_evidence(job_key: tuple[str, str], evidence: dict[str, Any]) -> Path:
    path = folder_for(job_key) / EVIDENCE_FILE
    path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False, default=str) + "\n")
    return path


def kill_switch_engaged() -> bool:
    return config.stop_file().exists()
