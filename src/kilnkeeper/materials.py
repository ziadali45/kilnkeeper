"""Glaze materials and their stock ledger.

Stock is tracked in milligrams (colorants are weighed in grams against
kilograms of base; grams would round recipes) and inventory value in
integer cents. Both are derived from an append-only movement ledger —
purchase / consume / adjust / waste / return — so the balance can never
drift from the movements that explain it. Consumption is valued at the
weighted-average cost of what is on hand, and the rounding residue stays
in inventory: cents are never invented. Stock may never go negative.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    ValidationError,
    require_actor,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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
    row = store.one("SELECT * FROM materials WHERE id = ?", (material_id,))
    if row is None:
        raise NotFoundError(
            f"no material with id {material_id}", details={"material_id": material_id}
        )
    return _material_from_row(row)


def create_material(
    store: Store,
    *,
    name: str,
    actor: str,
    reorder_threshold_mg: int = 0,
    hazard: str = "",
    food_safe_blocker: bool = False,
) -> Material:
    actor = require_actor(actor)
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError("material name must not be blank")
    if hazard not in HAZARDS:
        raise ValidationError(f"hazard must be one of {HAZARDS}, got {hazard!r}")
    if reorder_threshold_mg < 0:
        raise ValidationError("reorder_threshold_mg must not be negative")
    # Lead and cadmium compounds can never be in a food-safe glaze; the
    # blocker follows from the hazard rather than trusting a second flag.
    blocker = food_safe_blocker or hazard in ("lead", "cadmium")
    stamp = format_instant(now_utc())
    with store.transaction():
        clash = store.one("SELECT id FROM materials WHERE name = ?", (cleaned,))
        if clash is not None:
            raise ConflictError(
                f"a material named {cleaned!r} already exists",
                details={"material_id": int(clash["id"])},
            )
        cursor = store.execute(
            "INSERT INTO materials (name, reorder_threshold_mg, hazard, food_safe_blocker,"
            " status, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (cleaned, reorder_threshold_mg, hazard, int(blocker), stamp, stamp),
        )
        material_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="material.created",
            entity="material",
            entity_id=material_id,
            detail={"name": cleaned, "hazard": hazard},
        )
        return get_material(store, material_id)


def retire_material(store: Store, material_id: int, *, actor: str) -> Material:
    actor = require_actor(actor)
    with store.transaction():
        material = get_material(store, material_id)
        if material.status == "retired":
            return material
        store.execute(
            "UPDATE materials SET status = 'retired', updated_at = ? WHERE id = ?",
            (format_instant(now_utc()), material_id),
        )
        store.audit(
            actor=actor, action="material.retired", entity="material", entity_id=material_id
        )
        return get_material(store, material_id)


def list_materials(store: Store, *, status: str | None = None) -> list[Material]:
    if status is not None and status not in MATERIAL_STATUSES:
        raise ValidationError(f"status must be one of {MATERIAL_STATUSES}, got {status!r}")
    if status is None:
        rows = store.all("SELECT * FROM materials ORDER BY name COLLATE NOCASE, id")
    else:
        rows = store.all(
            "SELECT * FROM materials WHERE status = ? ORDER BY name COLLATE NOCASE, id",
            (status,),
        )
    return [_material_from_row(row) for row in rows]


def _record_movement(
    store: Store,
    *,
    material_id: int,
    kind: str,
    amount_mg: int,
    value_cents: int,
    actor: str,
    source_type: str | None = None,
    source_id: int | None = None,
    note: str = "",
) -> StockMovement:
    if source_type is not None and source_id is not None:
        existing = store.one(
            "SELECT * FROM stock_movements WHERE source_type = ? AND source_id = ?"
            " AND material_id = ?",
            (source_type, source_id, material_id),
        )
        if existing is not None:
            if int(existing["amount_mg"]) != amount_mg or str(existing["kind"]) != kind:
                raise ConflictError(
                    "stock source already recorded with different terms",
                    details={"movement_id": int(existing["id"])},
                )
            return _movement_from_row(existing)
    cursor = store.execute(
        "INSERT INTO stock_movements (material_id, kind, amount_mg, value_cents,"
        " source_type, source_id, note, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            material_id,
            kind,
            amount_mg,
            value_cents,
            source_type,
            source_id,
            note.strip(),
            actor,
            format_instant(now_utc()),
        ),
    )
    movement_id = int(cursor.lastrowid or 0)
    row = store.one("SELECT * FROM stock_movements WHERE id = ?", (movement_id,))
    assert row is not None  # just inserted in this transaction
    return _movement_from_row(row)


def stock_balance_mg(store: Store, material_id: int) -> int:
    total = store.scalar(
        "SELECT COALESCE(SUM(amount_mg), 0) FROM stock_movements WHERE material_id = ?",
        (material_id,),
    )
    return total if isinstance(total, int) else 0


def stock_value_cents(store: Store, material_id: int) -> int:
    total = store.scalar(
        "SELECT COALESCE(SUM(value_cents), 0) FROM stock_movements WHERE material_id = ?",
        (material_id,),
    )
    return total if isinstance(total, int) else 0


def stock_movements(store: Store, material_id: int) -> list[StockMovement]:
    get_material(store, material_id)
    rows = store.all(
        "SELECT * FROM stock_movements WHERE material_id = ? ORDER BY id", (material_id,)
    )
    return [_movement_from_row(row) for row in rows]


def record_purchase(
    store: Store,
    material_id: int,
    *,
    amount_mg: int,
    total_cost_cents: int,
    actor: str,
    note: str = "",
) -> StockMovement:
    actor = require_actor(actor)
    if amount_mg <= 0:
        raise ValidationError("purchase amount must be greater than zero")
    if total_cost_cents < 0:
        raise ValidationError("purchase cost must not be negative")
    with store.transaction():
        material = get_material(store, material_id)
        if material.status != "active":
            raise ConflictError(f"material {material_id} is retired and cannot be purchased")
        movement = _record_movement(
            store,
            material_id=material_id,
            kind="purchase",
            amount_mg=amount_mg,
            value_cents=total_cost_cents,
            actor=actor,
            note=note,
        )
        store.audit(
            actor=actor,
            action="material.purchased",
            entity="material",
            entity_id=material_id,
            detail={"amount_mg": amount_mg, "total_cost_cents": total_cost_cents},
        )
        return movement


def consume_material(
    store: Store,
    material_id: int,
    *,
    amount_mg: int,
    actor: str,
    source_type: str | None = None,
    source_id: int | None = None,
    note: str = "",
) -> StockMovement:
    """Consume stock at weighted-average cost; never below zero."""
    actor = require_actor(actor)
    if amount_mg <= 0:
        raise ValidationError("consumption amount must be greater than zero")
    with store.transaction():
        get_material(store, material_id)
        if source_type is not None and source_id is not None:
            existing = store.one(
                "SELECT * FROM stock_movements WHERE source_type = ? AND source_id = ?"
                " AND material_id = ?",
                (source_type, source_id, material_id),
            )
            if existing is not None:
                return _record_movement(
                    store,
                    material_id=material_id,
                    kind="consume",
                    amount_mg=-amount_mg,
                    value_cents=int(existing["value_cents"]),
                    actor=actor,
                    source_type=source_type,
                    source_id=source_id,
                    note=note,
                )
        balance = stock_balance_mg(store, material_id)
        if amount_mg > balance:
            raise InsufficientStockError(
                f"material {material_id} has {balance} mg in stock, {amount_mg} mg requested",
                details={
                    "material_id": material_id,
                    "available_mg": balance,
                    "requested_mg": amount_mg,
                },
            )
        value = stock_value_cents(store, material_id)
        # Weighted-average cost of the consumed share, rounded half-up;
        # consuming everything takes the whole remaining value exactly.
        consumed_value = (2 * value * amount_mg + balance) // (2 * balance)
        return _record_movement(
            store,
            material_id=material_id,
            kind="consume",
            amount_mg=-amount_mg,
            value_cents=-consumed_value,
            actor=actor,
            source_type=source_type,
            source_id=source_id,
            note=note,
        )


def _proportional_value_cents(value_cents: int, balance_mg: int, amount_mg: int) -> int:
    """Signed share of inventory value for a signed stock change, half-up."""
    if balance_mg <= 0 or value_cents == 0 or amount_mg == 0:
        return 0
    numerator = value_cents * amount_mg
    if numerator >= 0:
        return (2 * numerator + balance_mg) // (2 * balance_mg)
    return -((2 * -numerator + balance_mg) // (2 * balance_mg))


def adjust_stock(
    store: Store, material_id: int, *, amount_mg: int, note: str, actor: str
) -> StockMovement:
    """Stocktake correction; signed, note mandatory, never below zero."""
    actor = require_actor(actor)
    if amount_mg == 0:
        raise ValidationError("a stock adjustment of zero explains nothing; skip it")
    if not note.strip():
        raise ValidationError("a stock adjustment needs a note")
    with store.transaction():
        get_material(store, material_id)
        balance = stock_balance_mg(store, material_id)
        if balance + amount_mg < 0:
            raise InsufficientStockError(
                f"adjustment would take material {material_id} below zero",
                details={
                    "material_id": material_id,
                    "available_mg": balance,
                    "requested_mg": -amount_mg,
                },
            )
        value_delta = _proportional_value_cents(
            stock_value_cents(store, material_id), balance, amount_mg
        )
        movement = _record_movement(
            store,
            material_id=material_id,
            kind="adjust",
            amount_mg=amount_mg,
            value_cents=value_delta,
            actor=actor,
            note=note,
        )
        store.audit(
            actor=actor,
            action="material.adjusted",
            entity="material",
            entity_id=material_id,
            detail={"amount_mg": amount_mg, "note": note.strip()},
        )
        return movement


def waste_stock(
    store: Store, material_id: int, *, amount_mg: int, note: str, actor: str
) -> StockMovement:
    """Write off spilled/contaminated stock; note mandatory."""
    actor = require_actor(actor)
    if amount_mg <= 0:
        raise ValidationError("waste amount must be greater than zero")
    if not note.strip():
        raise ValidationError("recording waste needs a note")
    with store.transaction():
        get_material(store, material_id)
        balance = stock_balance_mg(store, material_id)
        if amount_mg > balance:
            raise InsufficientStockError(
                f"material {material_id} has {balance} mg in stock, {amount_mg} mg requested",
                details={
                    "material_id": material_id,
                    "available_mg": balance,
                    "requested_mg": amount_mg,
                },
            )
        value_delta = _proportional_value_cents(
            stock_value_cents(store, material_id), balance, -amount_mg
        )
        movement = _record_movement(
            store,
            material_id=material_id,
            kind="waste",
            amount_mg=-amount_mg,
            value_cents=value_delta,
            actor=actor,
            note=note,
        )
        store.audit(
            actor=actor,
            action="material.wasted",
            entity="material",
            entity_id=material_id,
            detail={"amount_mg": amount_mg, "note": note.strip()},
        )
        return movement


def return_stock(
    store: Store, material_id: int, *, amount_mg: int, note: str, actor: str
) -> StockMovement:
    """Return unused dry material to stock, valued at the average cost."""
    actor = require_actor(actor)
    if amount_mg <= 0:
        raise ValidationError("return amount must be greater than zero")
    if not note.strip():
        raise ValidationError("returning stock needs a note")
    with store.transaction():
        get_material(store, material_id)
        balance = stock_balance_mg(store, material_id)
        value_delta = _proportional_value_cents(
            stock_value_cents(store, material_id), balance, amount_mg
        )
        movement = _record_movement(
            store,
            material_id=material_id,
            kind="return",
            amount_mg=amount_mg,
            value_cents=value_delta,
            actor=actor,
            note=note,
        )
        store.audit(
            actor=actor,
            action="material.returned",
            entity="material",
            entity_id=material_id,
            detail={"amount_mg": amount_mg, "note": note.strip()},
        )
        return movement
