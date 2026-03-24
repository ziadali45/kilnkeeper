"""Migration 18 rebuilds charges for class/shop kinds; rows must survive."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from kilnkeeper.billing import create_charge, member_balance_cents
from kilnkeeper.schema import MIGRATIONS
from kilnkeeper.store import Store


def _build_v17_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for version, statements in enumerate(MIGRATIONS[:17], start=1):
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
        " source_id, created_by, created_at) VALUES (1, 1, 'glaze', 250,"
        " 'glaze application', 'glaze_application', 4, 'desk', '2026-12-02T00:00:00.000000Z')"
    )
    conn.commit()
    conn.close()


def test_migration_18_preserves_charges_and_indexes(tmp_path: Path) -> None:
    path = tmp_path / "studio.db"
    _build_v17_database(path)
    with Store.open(path) as store:
        assert store.schema_version() == len(MIGRATIONS)
        rows = store.all("SELECT id, kind, amount_cents FROM charges ORDER BY id")
        assert [(row["id"], row["kind"], row["amount_cents"]) for row in rows] == [
            (1, "glaze", 250)
        ]
        indexes = {
            row["name"]
            for row in store.all(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'charges'"
            )
        }
        assert {"charges_source_idx", "charges_member_idx", "charges_created_kind_idx"} <= indexes
        for kind, source in (("class", "enrolment"), ("shop", "shop_sale")):
            charge = create_charge(
                store,
                member_id=1,
                kind=kind,
                amount_cents=1000,
                description=f"{kind} charge",
                actor="desk",
                source_type=source,
                source_id=1,
            )
            again = create_charge(
                store,
                member_id=1,
                kind=kind,
                amount_cents=1000,
                description=f"{kind} charge",
                actor="desk",
                source_type=source,
                source_id=1,
            )
            assert again.id == charge.id
        assert member_balance_cents(store, 1) == 250 + 2000
