"""Kiln load and load-item records with their read queries.

Split from :mod:`kilnkeeper.loads` (planning and lifecycle) so the
records can be imported without the billing/waitlist stack.
``loads`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, parse_instant

STATES = ("planned", "firing", "cooling", "unloaded", "cancelled")
OUTCOMES = ("ok", "cracked", "melted", "underfired")
_LOAD_TRANSITIONS = {
    "planned": ("firing", "cancelled"),
    "firing": ("cooling",),
    "cooling": ("unloaded",),
    "unloaded": (),
    "cancelled": (),
}


@dataclass(frozen=True)
class KilnLoad:
    id: int
    kiln_resource_id: int
    program_id: int
    window: Window
    state: str
    created_by: str
    item_count: int
    used_units: int

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kiln_resource_id": self.kiln_resource_id,
            "program_id": self.program_id,
            "window": self.window.to_dict(),
            "state": self.state,
            "created_by": self.created_by,
            "item_count": self.item_count,
            "used_units": self.used_units,
        }


@dataclass(frozen=True)
class LoadItem:
    id: int
    load_id: int
    piece_id: int
    shelf_units: int
    fee_cents: int
    gross_fee_cents: int
    covered_units: int
    membership_period_id: int | None
    outcome: str | None
    rush_fee_cents: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "load_id": self.load_id,
            "piece_id": self.piece_id,
            "shelf_units": self.shelf_units,
            "fee_cents": self.fee_cents,
            "gross_fee_cents": self.gross_fee_cents,
            "covered_units": self.covered_units,
            "membership_period_id": self.membership_period_id,
            "outcome": self.outcome,
            "rush_fee_cents": self.rush_fee_cents,
        }


def _load_from_row(store: Store, row: sqlite3.Row) -> KilnLoad:
    load_id = int(row["id"])
    if "item_count" in set(row.keys()):
        item_count = int(row["item_count"])
        used_units = int(row["used_units"])
    else:
        totals = store.one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(shelf_units), 0) AS units"
            " FROM kiln_load_items WHERE load_id = ?",
            (load_id,),
        )
        item_count = int(totals["n"]) if totals else 0
        used_units = int(totals["units"]) if totals else 0
    return KilnLoad(
        id=load_id,
        kiln_resource_id=int(row["kiln_resource_id"]),
        program_id=int(row["program_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        state=str(row["state"]),
        created_by=str(row["created_by"]),
        item_count=item_count,
        used_units=used_units,
    )


def get_load(store: Store, load_id: int) -> KilnLoad:
    return _load_from_row(store, get_or_404(store, "kiln load", load_id))


def item_from_row(row: sqlite3.Row) -> LoadItem:
    return LoadItem(
        id=int(row["id"]),
        load_id=int(row["load_id"]),
        piece_id=int(row["piece_id"]),
        shelf_units=int(row["shelf_units"]),
        fee_cents=int(row["fee_cents"]),
        gross_fee_cents=int(row["gross_fee_cents"]),
        covered_units=int(row["covered_units"]),
        membership_period_id=row["membership_period_id"],
        outcome=row["outcome"],
        rush_fee_cents=int(row["rush_fee_cents"]),
    )


def load_items(store: Store, load_id: int) -> list[LoadItem]:
    get_load(store, load_id)
    rows = store.all("SELECT * FROM kiln_load_items WHERE load_id = ? ORDER BY id", (load_id,))
    return [item_from_row(row) for row in rows]


def list_loads(
    store: Store,
    *,
    kiln_resource_id: int | None = None,
    state: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[KilnLoad]:
    builder = ClauseBuilder().eq("kiln_resource_id", kiln_resource_id)
    builder.choice("state", state, STATES)
    page, page_params = page_clause(limit, offset)
    sql = (
        "SELECT kiln_loads.*, COUNT(items.id) AS item_count,"
        " COALESCE(SUM(items.shelf_units), 0) AS used_units"
        " FROM kiln_loads LEFT JOIN kiln_load_items items ON items.load_id = kiln_loads.id"
        f"{builder.where()} GROUP BY kiln_loads.id"
        f" ORDER BY kiln_loads.starts_at, kiln_loads.id{page}"
    )
    rows = store.all(sql, [*builder.params, *page_params])
    return [_load_from_row(store, row) for row in rows]
