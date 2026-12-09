"""Shared fixtures. Everything here is offline: no network, no real secrets, no writes outside tmp_path."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobbot.contracts import Posting, StoredJob
from jobbot.resource_access.job_store import JobStore
from jobbot.utilities import config, http

NOW = datetime(2026, 5, 10, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retries and pacing never sleep in tests."""

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(http, "nap", lambda _seconds: None)
    monkeypatch.setattr(http, "pause", instant)


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test writes under tmp_path/data (bronze, warehouse, reports, CVs). Never the repository's data/ folder.

    Secrets point at an empty folder by default, so no test can read the owner's ~/.config/job-bot.
    """
    root = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", root)
    monkeypatch.setattr(config, "CVS_DIR", root / "cvs")
    monkeypatch.setattr(config, "ATTACHMENTS_DIR", root / "attachments")
    monkeypatch.setattr(config, "SECRETS_DIR", tmp_path / "no-secrets")
    return root


@pytest.fixture
def secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str, str], None]:
    """Write fake secret files into a temporary ~/.config/job-bot. Returns a setter: secrets(name, text)."""
    folder = tmp_path / "secrets"
    folder.mkdir()
    monkeypatch.setattr(config, "SECRETS_DIR", folder)

    def put(name: str, text: str) -> None:
        (folder / name).write_text(text)

    return put


@pytest.fixture
def store(data_dir: Path) -> JobStore:
    db = JobStore(config.warehouse_path())
    yield db
    db.close()


def posting(**overrides) -> Posting:
    fields = dict(
        source="adzuna",
        ext_id="1",
        title="AI Engineer",
        company="Acme",
        location="Remote UK",
        url="https://example.test/1",
        apply_type="external",
        description="Python and Terraform for LLM agents.",
    )
    fields.update(overrides)
    return Posting(**fields)


def job(**overrides) -> StoredJob:
    fields = dict(
        source="adzuna",
        ext_id="1",
        title="Senior AI Engineer",
        company="Acme",
        location="Remote UK",
        url="https://example.test/1",
        apply_type="external",
        status="shortlist",
        score=70,
        final_score=110,
        screened=True,
        jev_location=0.9,
        jev_seniority="senior",
        jev_fit=3.0,
        jev_redflag=0.1,
    )
    fields.update(overrides)
    return StoredJob(**fields)
