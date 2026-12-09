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


# The two storage modules: the bronze manifest (raw_store) and the warehouse (job_store).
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


def test_the_mailbox_is_only_touched_through_mailbox_access():
    offenders = [p.name for p in SRC.rglob("*.py") if "imaplib" in set(_imports(p)) and p.name != "mailbox_access.py"]
    assert offenders == []


def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])
    assert exit_info.value.code == 0
    text = capsys.readouterr().out
    for command in ("discover", "screen", "ats", "pick", "replies", "daily"):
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
