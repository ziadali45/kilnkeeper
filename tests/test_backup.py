import json
import os
import stat
from pathlib import Path

import pytest

from kilnkeeper.backup import create_backup, manifest_path_for, verify_backup
from kilnkeeper.errors import ConflictError, EnvironmentError_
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
