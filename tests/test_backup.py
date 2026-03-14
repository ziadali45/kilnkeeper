import json
import os
import stat
from pathlib import Path

import pytest

from kilnkeeper.backup import (
    build_manifest,
    create_backup,
    manifest_path_for,
    restore_backup,
    verify_backup,
)
from kilnkeeper.errors import ConflictError, EnvironmentError_, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.store import Store

ACTOR = "desk"


def test_create_and_verify_backup(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    destination = tmp_path / "studio-backup.db"
    payload = create_backup(store, destination, actor=ACTOR)
    assert payload["integrity_check"] == "ok"
    manifest = json.loads(manifest_path_for(destination).read_text(encoding="utf-8"))
    assert manifest["format"] == "kilnkeeper.backup"
    assert manifest["table_counts"]["members"] == 1
    assert manifest["sha256"] == payload["sha256"]
    if os.name == "posix":
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
        assert stat.S_IMODE(manifest_path_for(destination).stat().st_mode) == 0o600
    verified = verify_backup(destination)
    assert verified["ok"] is True
    assert verified["checksum_verified"] is True
    with pytest.raises(ConflictError):
        create_backup(store, destination, actor=ACTOR)
    audit = store.one("SELECT detail FROM audit_log WHERE action = 'backup.created'")
    assert json.loads(str(audit["detail"]))["destination"] == "studio-backup.db"


def test_verify_detects_tampering(store: Store, tmp_path: Path) -> None:
    destination = tmp_path / "backup.db"
    create_backup(store, destination, actor=ACTOR)
    data = bytearray(destination.read_bytes())
    data[-10] ^= 0xFF
    destination.write_bytes(bytes(data))
    with pytest.raises(EnvironmentError_) as caught:
        verify_backup(destination)
    assert caught.value.exit_status == 2
    assert caught.value.details["check"] == "sha256"


def test_verify_no_manifest_is_honest(store: Store, tmp_path: Path) -> None:
    destination = tmp_path / "backup.db"
    create_backup(store, destination, actor=ACTOR)
    manifest_path_for(destination).unlink()
    with pytest.raises(EnvironmentError_):
        verify_backup(destination)
    payload = verify_backup(destination, no_manifest=True)
    assert payload["ok"] is True
    assert payload["checksum_verified"] is False


def test_restore_into_fresh_path(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    backup = tmp_path / "backup.db"
    create_backup(store, backup, actor=ACTOR)
    target = tmp_path / "restored.db"
    payload = restore_backup(backup, target, actor=ACTOR)
    assert payload["safety_backup"] is None
    restored = Store.open(target, create=False)
    try:
        assert restored.scalar("SELECT COUNT(*) FROM members") == 1
        audit = restored.one("SELECT detail FROM audit_log WHERE action = 'backup.restored'")
        assert json.loads(str(audit["detail"]))["source"] == "backup.db"
    finally:
        restored.close()


def test_restore_over_live_database_takes_safety_backup(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    backup = tmp_path / "backup.db"
    create_backup(store, backup, actor=ACTOR)
    create_member(store, name="Grace", email="grace@example.org", actor=ACTOR)
    target = Path(str(store.path))
    store.close()
    with pytest.raises(ConflictError):
        restore_backup(backup, target, actor=ACTOR)
    payload = restore_backup(backup, target, actor=ACTOR, force=True)
    safety = Path(str(payload["safety_backup"]))
    assert safety.exists()
    assert verify_backup(safety)["ok"] is True
    restored = Store.open(target, create=False)
    try:
        emails = [row[0] for row in restored.all("SELECT email FROM members ORDER BY email")]
        assert emails == ["ada@example.org"]
    finally:
        restored.close()
    # The safety backup really holds the pre-restore state.
    undo = tmp_path / "undo.db"
    restore_backup(safety, undo, actor=ACTOR)
    undone = Store.open(undo, create=False)
    try:
        assert undone.scalar("SELECT COUNT(*) FROM members") == 2
    finally:
        undone.close()


def test_restore_newer_schema_refused(store: Store, tmp_path: Path) -> None:
    import sqlite3

    backup = tmp_path / "backup.db"
    create_backup(store, backup, actor=ACTOR)
    connection = sqlite3.connect(str(backup))
    current = Store.expected_schema_version()
    connection.executemany(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, '2027-01-01T00:00:00Z')",
        [(version,) for version in range(current + 1, current + 3)],
    )
    connection.commit()
    connection.close()
    manifest_path_for(backup).write_text(json.dumps(build_manifest(backup)), encoding="utf-8")
    assert verify_backup(backup)["ok"] is True
    with pytest.raises(EnvironmentError_, match="newer Kilnkeeper"):
        restore_backup(backup, tmp_path / "target.db", actor=ACTOR)
    assert not (tmp_path / "target.db").exists()


def test_backup_onto_database_path_refused(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    before = (tmp_path / "studio.db").read_bytes()
    with pytest.raises(ValidationError):
        create_backup(store, tmp_path / "studio.db", actor=ACTOR, force=True)
    assert (tmp_path / "studio.db").read_bytes() == before
    assert not manifest_path_for(tmp_path / "studio.db").exists()


def test_restore_over_corrupt_target_preserves_it_aside(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    backup = tmp_path / "good.db"
    create_backup(store, backup, actor=ACTOR)
    target = tmp_path / "live.db"
    target.write_bytes(b"not a database at all")
    payload = restore_backup(backup, target, actor=ACTOR, force=True)
    safety = Path(str(payload["safety_backup"]))
    assert safety.read_bytes() == b"not a database at all"
    restored = Store.open(target, create=False)
    try:
        assert restored.scalar("SELECT COUNT(*) FROM members") == 1
    finally:
        restored.close()


def test_restore_over_empty_target(store: Store, tmp_path: Path) -> None:
    create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    backup = tmp_path / "good.db"
    create_backup(store, backup, actor=ACTOR)
    target = tmp_path / "live.db"
    target.write_bytes(b"")
    payload = restore_backup(backup, target, actor=ACTOR, force=True)
    assert Path(str(payload["safety_backup"])).read_bytes() == b""
    assert verify_backup(target, no_manifest=True)["ok"] is True


def test_backup_path_with_question_mark(store: Store, tmp_path: Path) -> None:
    destination = tmp_path / "bk?mode=rwc#x.sqlite"
    payload = create_backup(store, destination, actor=ACTOR)
    assert payload["integrity_check"] == "ok"
    assert verify_backup(destination)["ok"] is True


def test_verify_names_each_failed_check(store: Store, tmp_path: Path) -> None:
    with pytest.raises(EnvironmentError_) as caught:
        verify_backup(tmp_path / "missing.db")
    assert caught.value.details["check"] == "exists"
    destination = tmp_path / "backup.db"
    create_backup(store, destination, actor=ACTOR)
    manifest = manifest_path_for(destination)
    manifest.write_text("[]", encoding="utf-8")
    with pytest.raises(EnvironmentError_) as caught:
        verify_backup(destination)
    assert caught.value.details["check"] == "manifest"
    manifest.write_text('{"format": "other", "version": 9}', encoding="utf-8")
    with pytest.raises(EnvironmentError_, match="unrecognised"):
        verify_backup(destination)
    good = build_manifest(destination)
    good["database_bytes"] = 1
    manifest.write_text(json.dumps(good), encoding="utf-8")
    with pytest.raises(EnvironmentError_) as caught:
        verify_backup(destination)
    assert caught.value.details["check"] == "size"


def test_verify_rejects_non_database_and_empty_schema(tmp_path: Path) -> None:
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all" * 10)
    with pytest.raises(EnvironmentError_) as caught:
        verify_backup(junk, no_manifest=True)
    assert caught.value.details["check"] in {"database", "integrity_check", "schema"}
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    with pytest.raises(EnvironmentError_) as caught:
        verify_backup(empty, no_manifest=True)
    assert caught.value.details["check"] == "schema"


def test_restore_onto_itself_refused(store: Store, tmp_path: Path) -> None:
    destination = tmp_path / "backup.db"
    create_backup(store, destination, actor=ACTOR)
    with pytest.raises(EnvironmentError_, match="same file"):
        restore_backup(destination, destination, actor=ACTOR, force=True)
