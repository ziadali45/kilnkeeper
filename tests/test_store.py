import os
import sqlite3
import stat
from pathlib import Path

import pytest

from kilnkeeper.errors import EnvironmentError_
from kilnkeeper.schema import MIGRATIONS
from kilnkeeper.store import Store


def test_open_missing_database_refused(tmp_path: Path) -> None:
    with pytest.raises(EnvironmentError_):
        Store.open(tmp_path / "nope.db")


def test_create_applies_all_migrations(tmp_path: Path) -> None:
    with Store.open(tmp_path / "studio.db", create=True) as store:
        assert store.schema_version() == len(MIGRATIONS)
        assert store.migrate() == []


def test_failed_migration_batch_rolls_back_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kilnkeeper.store as store_module

    broken = [
        ["CREATE TABLE first_table (id INTEGER PRIMARY KEY)"],
        ["CREATE TABLE second_table (id INTEGER PRIMARY KEY)", "NOT SQL AT ALL"],
    ]
    monkeypatch.setattr(store_module, "MIGRATIONS", broken)
    with pytest.raises(sqlite3.OperationalError), Store.open(tmp_path / "studio.db", create=True):
        pass
    # Nothing from the batch survived: no tables, no version rows.
    with Store.open(tmp_path / "studio.db", migrate=False) as store:
        tables = {
            row["name"] for row in store.all("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "first_table" not in tables
        assert store.applied_migrations() == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes only")
def test_database_file_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "studio.db"
    with Store.open(path, create=True):
        pass
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_transaction_rolls_back_on_error(memory_store: Store) -> None:
    with pytest.raises(RuntimeError), memory_store.transaction():
        memory_store.audit(actor="desk", action="test", entity="member", entity_id=1)
        raise RuntimeError("boom")
    assert memory_store.scalar("SELECT COUNT(*) FROM audit_log") == 0


def test_nested_transaction_joins_outer(memory_store: Store) -> None:
    with pytest.raises(RuntimeError), memory_store.transaction():
        with memory_store.transaction():
            memory_store.audit(actor="desk", action="test", entity="member", entity_id=1)
        raise RuntimeError("outer fails after inner succeeded")
    assert memory_store.scalar("SELECT COUNT(*) FROM audit_log") == 0


def test_savepoint_rolls_back_one_row(memory_store: Store) -> None:
    with memory_store.transaction():
        memory_store.audit(actor="desk", action="keep", entity="member", entity_id=1)
        with pytest.raises(RuntimeError), memory_store.savepoint("row_2"):
            memory_store.audit(actor="desk", action="drop", entity="member", entity_id=2)
            raise RuntimeError("bad row")
    actions = [row["action"] for row in memory_store.all("SELECT action FROM audit_log")]
    assert actions == ["keep"]


def test_audit_records_actor_and_detail(memory_store: Store) -> None:
    with memory_store.transaction():
        memory_store.audit(
            actor="front-desk",
            action="member.created",
            entity="member",
            entity_id=3,
            detail={"email": "ada@example.org"},
        )
    row = memory_store.one("SELECT * FROM audit_log")
    assert row is not None
    assert row["actor"] == "front-desk"
    assert '"ada@example.org"' in row["detail"]
