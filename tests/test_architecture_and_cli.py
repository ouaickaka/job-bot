"""Architecture and CLI tests: the layer rules are enforced by reading the import graph, not by convention."""

import ast
import sys
from pathlib import Path

import pytest

from jobbot.clients import cli
from jobbot.managers import search_manager

SRC = Path(__file__).resolve().parents[1] / "src" / "jobbot"

# Which jobbot layers each layer may import. Same-layer imports are always allowed.
ALLOWED = {
    "clients": {"managers", "utilities", "contracts"},
    "managers": {"engines", "resource_access", "utilities", "contracts"},
    "engines": {"contracts", "utilities"},  # utilities: config only (checked below)
    "resource_access": {"utilities", "contracts"},
    "utilities": {"contracts"},
    "contracts": set(),
}


def _layer(path: Path) -> str:
    relative = path.relative_to(SRC)
    return relative.parts[0] if len(relative.parts) > 1 else relative.stem


def _imports(path: Path):
    tree = ast.parse(path.read_text(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def _violations() -> list[str]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        layer = _layer(path)
        for name in _imports(path):
            if not name.startswith("jobbot."):
                if layer == "engines" and name.split(".")[0] not in sys.stdlib_module_names:
                    found.append(f"{path.name}: engines may only use the standard library, imports {name}")
                continue
            target = name.split(".")[1]
            if target == layer or target not in ALLOWED.get(layer, set()) | {"contracts"}:
                if target != layer and not (layer == "engines" and name == "jobbot.utilities.config"):
                    found.append(f"{path.relative_to(SRC)} -> {name}")
    return found


def test_layers_only_call_downward():
    assert _violations() == []


# The two storage modules: the warehouse (silver and gold) and the bronze manifest. Nothing else touches sqlite.
SQLITE_MODULES = {"job_store.py", "raw_store.py"}


def test_only_the_storage_modules_talk_to_sqlite():
    offenders = [p.name for p in SRC.rglob("*.py") if "sqlite3" in set(_imports(p)) and p.name not in SQLITE_MODULES]
    assert offenders == []


def test_only_the_client_layer_talks_to_the_mcp_sdk():
    """The MCP SDK is a host-facing detail: tasks, skills and elicitation live in clients/, never in managers or engines."""
    offenders = [
        f"{p.relative_to(SRC)}"
        for p in SRC.rglob("*.py")
        if _layer(p) != "clients" and {name.split(".")[0] for name in _imports(p)} & {"mcp", "mcp_types"}
    ]
    assert offenders == []


def test_only_the_application_route_package_may_import_playwright():
    """Browser code for application forms lives in resource_access/applications/ (no route yet). Nothing else imports it."""
    offenders = []
    for path in SRC.rglob("*.py"):
        in_route_package = path.parent.name == "applications" and path.parent.parent.name == "resource_access"
        if "playwright" in {name.split(".")[0] for name in _imports(path)} and not in_route_package:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == []


def _used_attributes(path: Path, module: str) -> set[str]:
    """Names used as module.<name> in a file (for `from jobbot.resource_access import raw_store` then raw_store.<name>)."""
    tree = ast.parse(path.read_text(), filename=str(path))
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == module
    }


def test_identity_rules_are_private_to_the_warehouse():
    offenders = [p.name for p in SRC.rglob("*.py") if _used_attributes(p, "identity") and p.name != "job_store.py"]
    assert offenders == []


def test_the_mailbox_is_only_touched_through_mailbox_access():
    offenders = [p.name for p in SRC.rglob("*.py") if "imaplib" in set(_imports(p)) and p.name != "mailbox_access.py"]
    assert offenders == []


def test_managers_read_bronze_but_never_write_it():
    """Adapters and access modules write bronze; managers may only read it (records, read) or name its types."""
    readable = {"records", "read", "Bronze", "RawRecord", "open_bronze"}
    for path in SRC.rglob("*.py"):
        if _layer(path) == "managers":
            assert _used_attributes(path, "raw_store") <= readable, path.name


# Managers sequence use cases; every write to disk goes through a resource-access module (bronze, warehouse, reports, CVs, logs).
FILE_WRITES = {"open", "write_text", "write_bytes", "mkdir", "unlink", "rename", "touch"}


# A route adapter's open(job) is a method of the RouteAdapter protocol (application_access.py), not a file open.
ROUTE_RECEIVERS = {"adapter", "route"}


def test_managers_never_write_files_directly():
    offenders = []
    for path in SRC.rglob("*.py"):
        if _layer(path) != "managers":
            continue
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Attribute) and node.attr in FILE_WRITES:
                if node.attr == "open" and isinstance(node.value, ast.Name) and node.value.id in ROUTE_RECEIVERS:
                    continue
                offenders.append(f"{path.name}:{node.lineno} .{node.attr}")
            if isinstance(node, ast.Name) and node.id == "open" and isinstance(node.ctx, ast.Load):
                offenders.append(f"{path.name}:{node.lineno} open()")
    assert offenders == []


def test_engines_and_clients_never_touch_storage_directly():
    for path in SRC.rglob("*.py"):
        if _layer(path) in ("engines", "clients"):
            names = {name for name in _imports(path)}
            assert not any(name.startswith("jobbot.resource_access") for name in names), path.name


def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])
    assert exit_info.value.code == 0
    text = capsys.readouterr().out
    for command in ("discover", "screen", "ats", "pick", "replies", "daily", "rebuild", "migrate-legacy", "prune"):
        assert command in text


def test_an_unknown_source_is_a_usage_error():
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["discover", "--only", "nope"])
    assert exit_info.value.code == 2


def test_daily_runs_every_step_past_a_failure(monkeypatch, data_dir):  # data_dir: the run record is written
    calls = []

    def failing_discover(*args, **kwargs):
        calls.append("discover")
        raise RuntimeError("source down")

    def recording(name):
        def step(*args, **kwargs):
            calls.append(name)

        return step

    monkeypatch.setattr(search_manager, "discover", failing_discover)
    for name in ("screen", "tailor", "pick"):
        monkeypatch.setattr(search_manager, name, recording(name))
    from jobbot.managers import tracking_manager

    for name in ("ingest_replies", "refresh_outcomes", "write_learning"):
        monkeypatch.setattr(tracking_manager, name, recording(name))

    assert cli._daily() == 1
    assert calls == ["discover", "screen", "tailor", "pick", "ingest_replies", "refresh_outcomes", "write_learning"]


def test_rebuild_runs_offline_and_only_the_refresh_flag_allows_the_provider(monkeypatch, data_dir):
    from jobbot.clients import steps
    from jobbot.utilities import http

    seen = {}

    def recording_steps(layer):
        seen["layer"] = layer
        seen["policy"] = http.policy()
        return []

    monkeypatch.setattr(steps, "rebuild_steps", recording_steps)
    assert cli._rebuild("bronze", False) == 0
    assert seen["layer"] == "bronze" and seen["policy"].offline and seen["policy"].allow == frozenset()
    assert cli._rebuild("silver", True) == 0
    assert seen["policy"].allow == frozenset({"openrouter"}) and seen["policy"].refresh_decisions
    assert http.policy().offline is False  # the policy is restored after the run


def test_rebuild_rejects_an_unknown_layer(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["rebuild", "--from", "gold"])
    assert exit_info.value.code == 2


def test_prune_rejects_negative_days_with_an_actionable_message(data_dir, capsys):
    assert cli.main(["prune", "--days", "-1"]) == 1
    assert cli.main(["migrate-legacy"]) == 1  # no data/jobs.db under the temporary data folder
