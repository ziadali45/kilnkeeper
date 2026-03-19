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
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from kilnkeeper import __version__
from kilnkeeper.errors import ConflictError, EnvironmentError_, ValidationError, require_actor
from kilnkeeper.store import Store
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
    # Quote the filename so '?' or '#' in a path cannot break the URI.
    connection = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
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


def _fsync_file(path: Path) -> None:
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def _write_manifest_temp(destination: Path, manifest: dict[str, object]) -> Path:
    handle, temp_name = tempfile.mkstemp(
        dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    temp_path.chmod(0o600)
    return temp_path


def create_backup(
    store: Store,
    destination: Path,
    *,
    actor: str,
    force: bool = False,
) -> dict[str, object]:
    """Snapshot the database, verify it, then publish backup+manifest."""
    actor = require_actor(actor)
    manifest_destination = manifest_path_for(destination)
    if str(store.path) != ":memory:":
        # Publishing a backup (or its manifest) over the live database
        # replaces it with its own snapshot and the audit insert then
        # fails against a readonly file. Refuse before writing.
        for candidate in (destination, manifest_destination):
            if candidate.resolve() == store.path.resolve() or (
                candidate.exists() and store.path.exists() and candidate.samefile(store.path)
            ):
                raise ValidationError(
                    "backup destination is the database itself; choose another path",
                    details={"destination": candidate.name},
                )
    if not force and (destination.exists() or manifest_destination.exists()):
        raise ConflictError(
            f"{destination} already exists; pass --force to overwrite it",
            details={"destination": destination.name},
        )
    if not destination.parent.exists():
        raise EnvironmentError_(f"backup directory does not exist: {destination.parent}")
    handle, temp_name = tempfile.mkstemp(
        dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp"
    )
    os.close(handle)
    temp_path = Path(temp_name)
    manifest_temp: Path | None = None
    try:
        store.backup_to(temp_path)
        temp_path.chmod(0o600)
        _fsync_file(temp_path)
        # Verify before any manifest exists: a backup that fails is
        # deleted, never left wearing a good manifest.
        verify_backup(temp_path, no_manifest=True)
        manifest = build_manifest(temp_path)
        manifest_temp = _write_manifest_temp(manifest_destination, manifest)
        os.replace(temp_path, destination)
        os.replace(manifest_temp, manifest_destination)
        manifest_temp = None
    except BaseException:
        temp_path.unlink(missing_ok=True)
        if manifest_temp is not None:
            manifest_temp.unlink(missing_ok=True)
        raise
    with store.transaction():
        store.audit(
            actor=actor,
            action="backup.created",
            entity="backup",
            entity_id=None,
            detail={
                "destination": destination.name,
                "sha256_prefix": str(manifest["sha256"])[:16],
                "schema_version": manifest["schema_version"],
            },
        )
    return {
        "backup": str(destination),
        "manifest": str(manifest_destination),
        "sha256": manifest["sha256"],
        "database_bytes": manifest["database_bytes"],
        "schema_version": manifest["schema_version"],
        "table_counts": manifest["table_counts"],
        "integrity_check": manifest["integrity_check"],
    }


def restore_backup(
    backup_path: Path,
    target_path: Path,
    *,
    actor: str,
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    """Restore a verified backup into ``target_path``.

    The caller must not hold the target open. Overwriting a live
    database requires ``force`` and first takes a verified safety
    backup; if that fails, restore aborts with the target untouched.
    """
    actor = require_actor(actor)
    if backup_path.resolve() == target_path.resolve():
        raise EnvironmentError_("backup and target are the same file")
    verified = verify_backup(backup_path)
    schema_version = verified["schema_version"]
    assert isinstance(schema_version, int)
    if schema_version > Store.expected_schema_version():
        raise EnvironmentError_(
            f"backup schema {schema_version} needs a newer Kilnkeeper"
            f" (this build understands {Store.expected_schema_version()})",
            details={"check": "schema_direction", "schema_version": schema_version},
        )
    if not target_path.parent.exists():
        raise EnvironmentError_(f"database directory does not exist: {target_path.parent}")
    safety_path: Path | None = None
    if target_path.exists():
        if not force:
            raise ConflictError(
                f"{target_path} already exists; pass --force to restore over it"
                " (a safety backup is taken first)",
                details={"destination": target_path.name},
            )
        if not target_path.is_file():
            raise EnvironmentError_(f"restore target is not a file: {target_path}")
        stamp = (now or now_utc()).strftime("%Y%m%dT%H%M%SZ")
        safety_path = target_path.with_name(f"{target_path.name}.pre-restore-{stamp}")
        suffix = 2
        while safety_path.exists() or manifest_path_for(safety_path).exists():
            safety_path = target_path.with_name(f"{target_path.name}.pre-restore-{stamp}-{suffix}")
            suffix += 1
        try:
            verify_backup(target_path, no_manifest=True)
        except EnvironmentError_:
            # The target is corrupt or empty — exactly the case restore
            # exists for. It cannot be safety-backed-up, so preserve it
            # untouched beside the restored database instead of opening
            # it and aborting.
            os.replace(target_path, safety_path)
        else:
            current = Store.open(target_path, create=False, migrate=False)
            try:
                create_backup(current, safety_path, actor=actor)
            finally:
                current.close()
            verify_backup(safety_path)
    handle, temp_name = tempfile.mkstemp(
        dir=target_path.parent, prefix=f".{target_path.name}.", suffix=".tmp"
    )
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        shutil.copyfile(backup_path, temp_path)
        temp_path.chmod(0o600)
        _fsync_file(temp_path)
        verify_backup(temp_path, manifest_path=manifest_path_for(backup_path))
        os.replace(temp_path, target_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    restored = Store.open(target_path, create=False, migrate=True)
    try:
        with restored.transaction():
            restored.audit(
                actor=actor,
                action="backup.restored",
                entity="backup",
                entity_id=None,
                detail={
                    "source": backup_path.name,
                    "sha256_prefix": sha256_file(backup_path)[:16],
                    "safety_backup": safety_path.name if safety_path else None,
                    "schema_version": restored.schema_version(),
                },
            )
        final_schema = restored.schema_version()
    finally:
        restored.close()
    return {
        "restored_from": str(backup_path),
        "database": str(target_path),
        "schema_version": final_schema,
        "safety_backup": str(safety_path) if safety_path else None,
    }
