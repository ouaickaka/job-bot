"""ResourceAccess: the problem log, data/problems.jsonl. One JSON line per problem; the format is decided by the engine.

Nothing is sent anywhere. The file is append-only: this module never reads, rewrites or deletes it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jobbot.utilities import config

FILE_NAME = "problems.jsonl"


def append(entry: dict[str, Any]) -> Path:
    """Append one entry (already redacted and capped by disclosure_engine.problem_entry)."""
    path = config.DATA_DIR / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path
