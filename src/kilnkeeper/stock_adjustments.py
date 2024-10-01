"""Manual stock corrections: adjustments, waste and returns.

Every correction needs a note and lands in the same append-only
movement ledger as purchases and consumption. Found stock from a
positive adjustment enters at zero value — cents are never invented —
while waste and shrinkage leave at their proportional share of the
inventory value. Returns are capped at prior consumption.
"""

from __future__ import annotations

from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    ValidationError,
    require_actor,
)
from kilnkeeper.materials import (
    StockMovement,
    get_material,
    record_movement,
    stock_balance_mg,
    stock_value_cents,
)
from kilnkeeper.store import Store


def proportional_value_cents(value_cents: int, balance_mg: int, amount_mg: int) -> int:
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
        # Found stock has no cost basis: a positive adjustment adds
        # milligrams at zero value rather than inventing cents at the
        # average cost of stock that was actually paid for.
        value_delta = (
            0
            if amount_mg > 0
            else proportional_value_cents(stock_value_cents(store, material_id), balance, amount_mg)
        )
        movement = record_movement(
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
        value_delta = proportional_value_cents(
            stock_value_cents(store, material_id), balance, -amount_mg
        )
        movement = record_movement(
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


def returnable_mg(store: Store, material_id: int) -> int:
    """Consumed milligrams not yet returned; the cap on ``return_stock``."""
    row = store.one(
        "SELECT COALESCE(SUM(CASE WHEN kind = 'consume' THEN -amount_mg"
        " WHEN kind = 'return' THEN -amount_mg ELSE 0 END), 0) AS mg"
        " FROM stock_movements WHERE material_id = ?",
        (material_id,),
    )
    return int(row["mg"]) if row is not None else 0


def return_stock(
    store: Store, material_id: int, *, amount_mg: int, note: str, actor: str
) -> StockMovement:
    """Return unused dry material, capped at prior consumption.

    A return restores material that left stock through consumption, so it
    can never exceed consumed-minus-already-returned; value comes back at
    the average cost of what was consumed, not invented from thin air.
    """
    actor = require_actor(actor)
    if amount_mg <= 0:
        raise ValidationError("return amount must be greater than zero")
    if not note.strip():
        raise ValidationError("returning stock needs a note")
    with store.transaction():
        get_material(store, material_id)
        cap = returnable_mg(store, material_id)
        if amount_mg > cap:
            raise ConflictError(
                f"cannot return {amount_mg} mg of material {material_id}:"
                f" only {cap} mg was consumed and not yet returned",
                details={"material_id": material_id, "returnable_mg": cap},
            )
        consumed = store.one(
            "SELECT COALESCE(SUM(-amount_mg), 0) AS mg,"
            " COALESCE(SUM(-value_cents), 0) AS cents"
            " FROM stock_movements WHERE material_id = ? AND kind = 'consume'",
            (material_id,),
        )
        consumed_mg = int(consumed["mg"]) if consumed is not None else 0
        consumed_cents = int(consumed["cents"]) if consumed is not None else 0
        value_delta = proportional_value_cents(consumed_cents, consumed_mg, amount_mg)
        movement = record_movement(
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
