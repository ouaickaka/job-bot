"""ResourceAccess: bronze, the raw layer. Every external payload is written here exactly as received, and only once.

Layout:  data/bronze/<kind>/<source>/<YYYY-MM-DD>/<sha256>.<ext>.gz   (gzip with mtime 0, so the bytes are reproducible)
Manifest: data/bronze/manifest.db, table bronze(id, kind, source, fetched_at, sha256, path, request_meta, request_key).

Content addressing: the file name is the sha256 of the payload, so identical payloads share one file. A manifest row is
one (kind, payload, request): the same bytes answering two different requests get two rows and still one file.
request_key is the cache key (sha256 of the canonical request). It is an indexed copy, so lookups never parse JSON.

Bronze is append-only. The only delete is `prune`, which the retention rules in ops_manager drive.

This module and job_store.py are the only modules that import sqlite3. Bronze has its own database file, so raw writes
never contend with warehouse transactions.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobbot.utilities import config

KINDS = ("posting", "advert", "decision", "extraction", "email", "attachment", "writing", "application", "apply_link")
MANIFEST_NAME = "manifest.db"

_SCHEMA = (
    """create table if not exists bronze(
        id integer primary key autoincrement,
        kind text not null,
        source text not null,
        fetched_at text not null,
        sha256 text not null,
        path text not null,
        request_meta text not null,
        request_key text not null,
        unique(kind, sha256, request_key))""",
    "create index if not exists bronze_request on bronze(kind, request_key)",
    "create index if not exists bronze_fetched on bronze(fetched_at, id)",
)


@dataclass(frozen=True)
class RawRecord:
    id: int
    kind: str
    source: str
    fetched_at: datetime
    sha256: str
    path: str  # relative to the bronze root, posix style
    request_key: str
    query: dict[str, Any]  # the non-secret request identity (never credentials)
    status: int | None
    root: Path

    @property
    def file(self) -> Path:
        return self.root / self.path


def canonical_json(value: Any) -> bytes:
    """The one serialisation used for hashing: sorted keys, no spaces, UTF-8."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key_of(kind: str, source: str, request: Any) -> str:
    """Cache key: sha256 of the canonical request. Secrets must never be part of `request`."""
    return digest(canonical_json({"kind": kind, "source": source, "request": request}))


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _record(row: sqlite3.Row, root: Path) -> RawRecord:
    meta = json.loads(row["request_meta"])
    return RawRecord(
        id=row["id"],
        kind=row["kind"],
        source=row["source"],
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
        sha256=row["sha256"],
        path=row["path"],
        request_key=row["request_key"],
        query=meta.get("query", {}),
        status=meta.get("status"),
        root=root,
    )


class Bronze:
    """A connection to the bronze manifest. Use as a context manager, or via open_bronze()."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else config.bronze_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.root / MANIFEST_NAME)
        self._conn.row_factory = sqlite3.Row
        for statement in _SCHEMA:
            self._conn.execute(statement)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Bronze:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def record(
        self,
        kind: str,
        source: str,
        payload: bytes,
        *,
        ext: str,
        fetched_at: datetime | None = None,
        query: dict[str, Any] | None = None,
        status: int | None = None,
        request_key: str | None = None,
    ) -> RawRecord:
        """Store one payload exactly as received. Returns the existing row when this payload already answered this request."""
        if kind not in KINDS:
            raise ValueError(f"unknown bronze kind: {kind}")
        when = _utc(fetched_at or datetime.now(UTC))
        query = dict(query or {})
        key = request_key or key_of(kind, source, query)
        sha = digest(payload)
        found = self._conn.execute("select * from bronze where kind=? and sha256=? and request_key=?", (kind, sha, key)).fetchone()
        if found is not None:
            return _record(found, self.root)

        # One file per payload: reuse the path of an identical payload stored earlier (on any day).
        known = self._conn.execute("select path from bronze where kind=? and sha256=? limit 1", (kind, sha)).fetchone()
        rel = known["path"] if known is not None else f"{kind}/{source}/{when.date().isoformat()}/{sha}.{ext}.gz"
        target = self.root / rel
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            part.write_bytes(gzip.compress(payload, mtime=0))
            os.replace(part, target)

        meta = canonical_json({"query": query, "status": status}).decode()
        cursor = self._conn.execute(
            "insert into bronze(kind, source, fetched_at, sha256, path, request_meta, request_key) values(?,?,?,?,?,?,?)",
            (kind, source, when.isoformat(), sha, rel, meta, key),
        )
        self._conn.commit()
        return RawRecord(
            id=cursor.lastrowid,
            kind=kind,
            source=source,
            fetched_at=when,
            sha256=sha,
            path=rel,
            request_key=key,
            query=query,
            status=status,
            root=self.root,
        )

    def latest(self, kind: str, request_key: str) -> RawRecord | None:
        """The newest payload recorded for this request (the decision cache lookup)."""
        row = self._conn.execute(
            "select * from bronze where kind=? and request_key=? order by id desc limit 1", (kind, request_key)
        ).fetchone()
        return _record(row, self.root) if row is not None else None

    def records(self, kind: str | None = None) -> list[RawRecord]:
        """Every row in replay order (fetched time, then insertion), optionally for one kind."""
        if kind is None:
            rows = self._conn.execute("select * from bronze order by fetched_at, id")
        else:
            rows = self._conn.execute("select * from bronze where kind=? order by fetched_at, id", (kind,))
        return [_record(row, self.root) for row in rows.fetchall()]

    def prune(self, before: datetime, protect: Callable[[RawRecord], bool]) -> tuple[int, int]:
        """Delete rows fetched before `before` unless `protect` says keep. Returns (rows deleted, files deleted)."""
        cutoff = _utc(before).isoformat()
        rows = self._conn.execute("select * from bronze where fetched_at < ? order by id", (cutoff,)).fetchall()
        deleted_rows = 0
        deleted_files = 0
        for row in rows:
            record = _record(row, self.root)
            if protect(record):
                continue
            self._conn.execute("delete from bronze where id=?", (record.id,))
            deleted_rows += 1
            shared = self._conn.execute("select 1 from bronze where path=? limit 1", (record.path,)).fetchone()
            if shared is None and record.file.exists():
                record.file.unlink()
                deleted_files += 1
        self._conn.commit()
        self._remove_empty_folders()
        return deleted_rows, deleted_files

    def _remove_empty_folders(self) -> None:
        for folder in sorted(self.root.glob("*/*/*"), reverse=True):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()


def open_bronze(root: Path | None = None) -> Bronze:
    return Bronze(root)


def record(kind: str, source: str, payload: bytes, **kwargs: Any) -> RawRecord:
    """Open the manifest, store one payload, close it. Adapters call this before they parse anything."""
    with Bronze() as bronze:
        return bronze.record(kind, source, payload, **kwargs)


def records(kind: str | None = None) -> list[RawRecord]:
    with Bronze() as bronze:
        return bronze.records(kind)


def read(record_: RawRecord) -> bytes:
    """The original payload bytes (file access only: safe to call while the manifest is open)."""
    return gzip.decompress(record_.file.read_bytes())
