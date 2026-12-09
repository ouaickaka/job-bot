"""Apply step, resource access: the route registry, the per-job files and the kill switch. Offline, fakes only."""

from __future__ import annotations

import json

import pytest

from jobbot.contracts import JobBotError
from jobbot.resource_access import application_access, raw_store
from jobbot.utilities import config
from tests.fakes import FakeRoute


@pytest.fixture
def registry(monkeypatch):
    """An empty registry for each test; tests add the routes they need."""
    monkeypatch.setattr(application_access, "ROUTES", [])
    return application_access.ROUTES


def test_no_route_is_registered_by_default_so_every_advert_is_manual(monkeypatch):
    monkeypatch.setattr(application_access, "ROUTES", [])
    assert application_access.select_route("https://form.example.test/apply/1", "external") is None


def test_select_route_returns_the_first_route_whose_detect_accepts_the_url(registry):
    registry.append(FakeRoute("other", host="other.example.test"))
    wanted = FakeRoute("wanted")
    registry.append(wanted)
    assert application_access.select_route("https://form.example.test/x", "external") is wanted


def test_no_url_means_manual_even_with_a_route_registered(registry):
    registry.append(FakeRoute())
    assert application_access.select_route(None, "external") is None
    assert application_access.select_route("", "external") is None


def test_a_route_that_names_apply_types_only_takes_those(registry):
    registry.append(FakeRoute("greenhouse_only", apply_types=("greenhouse",)))
    assert application_access.select_route("https://form.example.test/x", "external") is None
    assert application_access.select_route("https://form.example.test/x", "greenhouse").name == "greenhouse_only"


def test_route_named_says_what_is_registered(registry):
    registry.append(FakeRoute("alpha"))
    assert application_access.route_named("alpha").name == "alpha"
    with pytest.raises(JobBotError, match="registered routes: alpha"):
        application_access.route_named("beta")


def test_the_fake_route_satisfies_the_protocol_surface():
    route = FakeRoute()
    for method in ("detect", "open", "read_questions", "fill", "screenshot", "submit_button_found", "submit", "close"):
        assert callable(getattr(route, method))
    assert not hasattr(route, "login")  # optional: absent unless asked for


def test_folder_names_are_safe_for_the_file_system():
    assert application_access.folder_name(("reed", "1234567")) == "reed-1234567"
    assert application_access.folder_name(("reed", "../../etc")) == "reed-.._.._etc"
    assert "/" not in application_access.folder_name(("ats", "a/b c"))


def test_a_run_is_saved_per_job_and_kept_in_bronze(data_dir):
    record = {"job": "reed:1", "mode": "dry_run", "at": "2026-05-10T09:00:00", "status": "filled", "questions": []}
    path = application_access.write_run(("reed", "1"), record, source="fake")

    assert path == data_dir / "applications" / "reed-1" / "run.json"
    assert json.loads(path.read_text()) == record
    assert application_access.read_run(("reed", "1")) == record
    rows = raw_store.records("application")
    assert len(rows) == 1 and rows[0].source == "fake" and rows[0].query["mode"] == "dry_run"
    assert json.loads(raw_store.read(rows[0])) == record


def test_reading_a_run_that_was_never_written_returns_none(data_dir):
    assert application_access.read_run(("reed", "404")) is None
    assert not application_access.submission_in_progress(("reed", "404"))  # reading must not create folders
    assert not (data_dir / "applications" / "reed-404").exists()


def test_the_submitting_marker_blocks_until_it_is_cleared(data_dir):
    key = ("reed", "2")
    application_access.write_submitting(key, {"at": "2026-05-10T09:00:00"})
    assert application_access.submission_in_progress(key)
    application_access.clear_submitting(key)
    assert not application_access.submission_in_progress(key)
    application_access.clear_submitting(key)  # clearing twice is harmless


def test_evidence_is_written_next_to_the_run(data_dir):
    path = application_access.write_evidence(("reed", "3"), {"reference": "R-9", "when": object()})
    assert path.name == "evidence.json"
    assert json.loads(path.read_text())["reference"] == "R-9"


def test_the_kill_switch_is_a_file_in_data(data_dir):
    assert config.stop_file() == data_dir / "STOP"
    assert not application_access.kill_switch_engaged()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "STOP").write_text("")
    assert application_access.kill_switch_engaged()
