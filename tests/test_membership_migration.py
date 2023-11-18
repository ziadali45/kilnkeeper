"""Migration 8 rebuilds charges; existing ledger rows must survive it."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from kilnkeeper.billing import create_charge, member_balance_cents
from kilnkeeper.schema import MIGRATIONS
from kilnkeeper.store import Store


def _build_v7_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for version, statements in enumerate(MIGRATIONS[:7], start=1):
        for statement in statements:
            conn.execute(statement)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, "2026-12-27T00:00:00Z"),
        )
    conn.execute(
        "INSERT INTO members (id, name, email, status, joined_on, created_at, updated_at)"
        " VALUES (1, 'Ada', 'ada@example.org', 'active', '2026-12-01',"
        " '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO charges (id, member_id, kind, amount_cents, description, source_type,"
        " source_id, created_by, created_at) VALUES (1, 1, 'booking', 1200,"
        " 'wheel booking', 'booking', 9, 'desk', '2026-12-02T00:00:00.000000Z')"
    )
    conn.execute(
        "INSERT INTO charges (id, member_id, kind, amount_cents, description, created_by,"
        " created_at, voided_at, voided_by, void_reason) VALUES (2, 1, 'manual', 500,"
        " 'clay', 'desk', '2026-12-02T01:00:00.000000Z', '2026-12-02T02:00:00.000000Z',"
        " 'desk', 'entered twice')"
    )
    conn.commit()
    conn.close()


def test_migration_8_preserves_charges_and_indexes(tmp_path: Path) -> None:
    path = tmp_path / "studio.db"
    _build_v7_database(path)
    with Store.open(path) as store:
        assert store.schema_version() == len(MIGRATIONS)
        rows = store.all("SELECT id, kind, amount_cents, void_reason FROM charges ORDER BY id")
        assert [(row["id"], row["kind"], row["amount_cents"]) for row in rows] == [
            (1, "booking", 1200),
            (2, "manual", 500),
        ]
        assert rows[1]["void_reason"] == "entered twice"
        indexes = {
            row["name"]
            for row in store.all(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'charges'"
            )
        }
        assert {"charges_source_idx", "charges_member_idx"} <= indexes
        # The widened kind CHECK accepts the new kinds, and the sourced
        # unique index still makes a repeated charge idempotent.
        charge = create_charge(
            store,
            member_id=1,
            kind="membership",
            amount_cents=9000,
            description="monthly plan",
            actor="desk",
            source_type="membership_period",
            source_id=1,
        )
        again = create_charge(
            store,
            member_id=1,
            kind="membership",
            amount_cents=9000,
            description="monthly plan",
            actor="desk",
            source_type="membership_period",
            source_id=1,
        )
        assert again.id == charge.id
        assert member_balance_cents(store, 1) == 1200 + 9000
        tables = {
            row["name"] for row in store.all("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "membership_plans",
            "membership_periods",
            "membership_freezes",
            "allowance_events",
        } <= tables
