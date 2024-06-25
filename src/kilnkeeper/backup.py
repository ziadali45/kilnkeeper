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
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from kilnkeeper import __version__
from kilnkeeper.errors import EnvironmentError_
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


def _fail(check: str, message: str) -> EnvironmentError_:
    return EnvironmentError_(message, details={"check": check})


def verify_backup(
    path: Path,
    *,
    manifest_path: Path | None = None,
    no_manifest: bool = False,
) -> dict[str, object]:
    """Verify a backup read-only; any failure is exit-2 unusable input."""
    if not path.is_file():
        raise _fail("exists", f"backup file does not exist: {path}")
    checks: list[dict[str, object]] = []

    def record(name: str, detail: str) -> None:
        checks.append({"check": name, "status": "ok", "detail": detail})

    manifest: dict[str, object] | None = None
    if not no_manifest:
        resolved_manifest = manifest_path or manifest_path_for(path)
        try:
            raw = json.loads(resolved_manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _fail("manifest", f"cannot read backup manifest: {exc}") from exc
        if not isinstance(raw, dict):
            raise _fail("manifest", "backup manifest must be a JSON object")
        if raw.get("format") != MANIFEST_FORMAT or raw.get("version") != MANIFEST_VERSION:
            raise _fail(
                "manifest",
                f"unrecognised backup manifest format/version:"
                f" {raw.get('format')!r} v{raw.get('version')!r}",
            )
        manifest = raw
        record("manifest", str(resolved_manifest.name))
        if path.stat().st_size != manifest.get("database_bytes"):
            raise _fail(
                "size",
                f"backup size {path.stat().st_size} does not match manifest"
                f" {manifest.get('database_bytes')}",
            )
        record("size", f"{path.stat().st_size} bytes")
        digest = sha256_file(path)
        if digest != manifest.get("sha256"):
            raise _fail("sha256", "backup checksum does not match the manifest")
        record("sha256", digest[:16])
    try:
        connection = _connect_readonly(path)
        try:
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity != "ok":
                raise _fail("integrity_check", f"integrity_check: {integrity}")
            record("integrity_check", "ok")
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise _fail("foreign_key_check", f"{len(violations)} foreign key violations")
            record("foreign_key_check", "ok")
            schema_version, contiguous = _schema_version(connection)
            if not contiguous or schema_version == 0:
                raise _fail("schema", "schema migrations are missing or not contiguous")
            record("schema", f"version {schema_version}")
            counts = table_counts(connection)
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise _fail("database", f"backup is not a readable database: {exc}") from exc
    if manifest is not None:
        if schema_version != manifest.get("schema_version"):
            raise _fail(
                "schema_version",
                f"backup schema {schema_version} does not match manifest"
                f" {manifest.get('schema_version')}",
            )
        record("schema_version", str(schema_version))
        if counts != manifest.get("table_counts"):
            raise _fail("table_counts", "table counts do not match the manifest")
        record("table_counts", f"{len(counts)} tables")
    return {
        "backup": str(path),
        "ok": True,
        "checksum_verified": manifest is not None,
        "schema_version": schema_version,
        "table_counts": counts,
        "checks": checks,
    }
