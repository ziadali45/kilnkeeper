"""Material and stock-movement records and read queries.

Split from :mod:`kilnkeeper.materials` (stock ledger writes);
``materials`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

HAZARDS = ("", "silica_dust", "toxic", "lead", "cadmium")
MATERIAL_STATUSES = ("active", "retired")
MOVEMENT_KINDS = ("purchase", "consume", "adjust", "waste", "return")


@dataclass(frozen=True)
class Material:
    id: int
    name: str
    reorder_threshold_mg: int
    hazard: str
    food_safe_blocker: bool
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "reorder_threshold_mg": self.reorder_threshold_mg,
            "hazard": self.hazard,
            "food_safe_blocker": self.food_safe_blocker,
            "status": self.status,
        }


@dataclass(frozen=True)
class StockMovement:
    id: int
    material_id: int
    kind: str
    amount_mg: int
    value_cents: int
    source_type: str | None
    source_id: int | None
    note: str
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "material_id": self.material_id,
            "kind": self.kind,
            "amount_mg": self.amount_mg,
            "value_cents": self.value_cents,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "note": self.note,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


def _material_from_row(row: sqlite3.Row) -> Material:
    return Material(
        id=int(row["id"]),
        name=str(row["name"]),
        reorder_threshold_mg=int(row["reorder_threshold_mg"]),
        hazard=str(row["hazard"]),
        food_safe_blocker=bool(row["food_safe_blocker"]),
        status=str(row["status"]),
    )


def _movement_from_row(row: sqlite3.Row) -> StockMovement:
    return StockMovement(
        id=int(row["id"]),
        material_id=int(row["material_id"]),
        kind=str(row["kind"]),
        amount_mg=int(row["amount_mg"]),
        value_cents=int(row["value_cents"]),
        source_type=row["source_type"],
        source_id=row["source_id"],
        note=str(row["note"]),
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
    )


def get_material(store: Store, material_id: int) -> Material:
    return _material_from_row(get_or_404(store, "material", material_id))
