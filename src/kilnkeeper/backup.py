"""Backup, verify and restore with a checksum manifest.

A backup is a consistent SQLite snapshot (online backup API, never a
raw copy of a live database) plus ``<dest>.manifest.json`` carrying
its size, SHA-256, schema version and per-table counts. Verify is
read-only; restore verifies first, refuses newer schemas, and takes a
verified safety backup before overwriting a live database. Nothing
here deletes a backup or a manifest: retention is the studio's job.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

from kilnkeeper import __version__
from kilnkeeper.timewin import format_instant, now_utc

MANIFEST_FORMAT = "kilnkeeper.backup"
MANIFEST_VERSION = 1


def manifest_path_for(destination: Path) -> Path:
    return destination.with_name(destination.name + ".manifest.json")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def table_counts(connection: sqlite3.Connection) -> dict[str, int]:
    """Row counts for every user table, discovered not hardcoded."""
    names = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    counts: dict[str, int] = {}
    for name in names:
        quoted = '"' + name.replace('"', '""') + '"'
        counts[name] = int(connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
    return counts


def _schema_version(connection: sqlite3.Connection) -> tuple[int, bool]:
    try:
        versions = sorted(
            int(row[0]) for row in connection.execute("SELECT version FROM schema_migrations")
        )
    except sqlite3.Error:
        return 0, False
    contiguous = versions == list(range(1, len(versions) + 1))
    return (versions[-1] if versions else 0), contiguous


def build_manifest(path: Path, *, created_at: datetime | None = None) -> dict[str, object]:
    """Manifest for an existing backup file, from the file itself."""
    connection = _connect_readonly(path)
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        schema_version, _contiguous = _schema_version(connection)
        counts = table_counts(connection)
    finally:
        connection.close()
    return {
        "format": MANIFEST_FORMAT,
        "version": MANIFEST_VERSION,
        "created_at": format_instant(created_at or now_utc()),
        "app_version": __version__,
        "schema_version": schema_version,
        "database_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "table_counts": counts,
        "integrity_check": integrity,
    }
