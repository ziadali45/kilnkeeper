"""Goods receiving against purchase orders.

A receipt is atomic across its lines: either every line posts its
sourced stock movement at actual cost, or nothing does. Over-receipt
is refused unless explicitly allowed with a note. ``request_id``
makes retries safe: the same payload replays the original receipt,
a different payload under the same id is a conflict.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.materials import receive_purchase
from kilnkeeper.purchase_orders import (
    OPEN_STATUSES,
    _recompute_status,
    get_line,
    get_purchase_order,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class ReceiptLine:
    id: int
    receipt_id: int
    purchase_order_line_id: int
    received_mg: int
    actual_cost_cents: int
    over_receipt: bool
    stock_movement_id: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "receipt_id": self.receipt_id,
            "purchase_order_line_id": self.purchase_order_line_id,
            "received_mg": self.received_mg,
            "actual_cost_cents": self.actual_cost_cents,
            "over_receipt": self.over_receipt,
            "stock_movement_id": self.stock_movement_id,
        }


@dataclass(frozen=True)
class GoodsReceipt:
    id: int
    purchase_order_id: int
    request_id: str | None
    note: str
    received_by: str
    received_at: str
    lines: tuple[ReceiptLine, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "purchase_order_id": self.purchase_order_id,
            "request_id": self.request_id,
            "note": self.note,
            "received_by": self.received_by,
            "received_at": self.received_at,
            "lines": [line.to_dict() for line in self.lines],
        }


def _receipt_line_from_row(row: sqlite3.Row) -> ReceiptLine:
    return ReceiptLine(
        id=int(row["id"]),
        receipt_id=int(row["receipt_id"]),
        purchase_order_line_id=int(row["purchase_order_line_id"]),
        received_mg=int(row["received_mg"]),
        actual_cost_cents=int(row["actual_cost_cents"]),
        over_receipt=bool(row["over_receipt"]),
        stock_movement_id=row["stock_movement_id"],
    )


def get_receipt(store: Store, receipt_id: int) -> GoodsReceipt:
    row = store.one("SELECT * FROM goods_receipts WHERE id = ?", (receipt_id,))
    if row is None:
        raise ConflictError(
            f"no goods receipt with id {receipt_id}", details={"receipt_id": receipt_id}
        )
    lines = store.all(
        "SELECT * FROM goods_receipt_lines WHERE receipt_id = ? ORDER BY id",
        (receipt_id,),
    )
    return GoodsReceipt(
        id=int(row["id"]),
        purchase_order_id=int(row["purchase_order_id"]),
        request_id=row["request_id"],
        note=str(row["note"]),
        received_by=str(row["received_by"]),
        received_at=str(row["received_at"]),
        lines=tuple(_receipt_line_from_row(line) for line in lines),
    )


def list_receipts(store: Store, order_id: int) -> list[GoodsReceipt]:
    get_purchase_order(store, order_id)
    rows = store.all(
        "SELECT * FROM goods_receipts WHERE purchase_order_id = ? ORDER BY id",
        (order_id,),
    )
    if not rows:
        return []
    ids = [int(row["id"]) for row in rows]
    marks = ", ".join("?" for _ in ids)
    line_rows = store.all(
        f"SELECT * FROM goods_receipt_lines WHERE receipt_id IN ({marks}) ORDER BY id",
        tuple(ids),
    )
    lines: dict[int, list[ReceiptLine]] = {receipt_id: [] for receipt_id in ids}
    for line_row in line_rows:
        lines[int(line_row["receipt_id"])].append(_receipt_line_from_row(line_row))
    return [
        GoodsReceipt(
            id=int(row["id"]),
            purchase_order_id=int(row["purchase_order_id"]),
            request_id=row["request_id"],
            note=str(row["note"]),
            received_by=str(row["received_by"]),
            received_at=str(row["received_at"]),
            lines=tuple(lines[int(row["id"])]),
        )
        for row in rows
    ]


# (line_id, received_mg, actual_cost_cents)
ReceiptInput = tuple[int, int, int]


def _replay(
    store: Store, order_id: int, request_id: str, inputs: list[ReceiptInput], note: str
) -> GoodsReceipt | None:
    row = store.one(
        "SELECT id, purchase_order_id FROM goods_receipts WHERE request_id = ?",
        (request_id,),
    )
    if row is None:
        return None
    existing = get_receipt(store, int(row["id"]))
    recorded = sorted(
        (line.purchase_order_line_id, line.received_mg, line.actual_cost_cents)
        for line in existing.lines
    )
    if (
        existing.purchase_order_id != order_id
        or recorded != sorted(inputs)
        or existing.note != note.strip()
    ):
        raise ConflictError(
            f"request_id {request_id!r} was already used with a different receipt",
            details={"request_id": request_id, "receipt_id": existing.id},
        )
    return existing


def receive_goods(
    store: Store,
    order_id: int,
    inputs: list[ReceiptInput],
    *,
    actor: str,
    request_id: str | None = None,
    allow_over_receipt: bool = False,
    allow_cost_variance: bool = False,
    note: str = "",
) -> GoodsReceipt:
    actor = require_actor(actor)
    if not inputs:
        raise ValidationError("a receipt needs at least one line")
    if len({line_id for line_id, _mg, _cost in inputs}) != len(inputs):
        raise ValidationError("a receipt cannot list the same line twice")
    for _line_id, received_mg, cost in inputs:
        if received_mg <= 0:
            raise ValidationError("received quantity must be positive")
        if cost < 0:
            raise ValidationError("actual cost must not be negative")
    if allow_over_receipt and not note.strip():
        raise ValidationError("over-receipt requires a note explaining it")
    if allow_cost_variance and not note.strip():
        raise ValidationError("cost variance requires a note explaining it")
    if request_id is not None and not request_id.strip():
        raise ValidationError("request_id must not be blank")
    with store.transaction():
        if request_id is not None:
            replayed = _replay(store, order_id, request_id, inputs, note)
            if replayed is not None:
                return replayed
        order = get_purchase_order(store, order_id)
        if order.status not in OPEN_STATUSES:
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; only open orders can receive goods",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        planned = []
        for line_id, received_mg, cost in inputs:
            line = get_line(store, line_id)
            if line.purchase_order_id != order_id:
                raise ValidationError(
                    f"line {line_id} does not belong to purchase order {order_id}"
                )
            if line.cancelled_at is not None:
                raise ConflictError(
                    f"line {line_id} is cancelled and cannot receive goods",
                    details={"line_id": line_id},
                )
            over = line.received_mg + received_mg > line.ordered_mg
            if over and not allow_over_receipt:
                raise ConflictError(
                    f"line {line_id}: receiving {received_mg} mg exceeds the"
                    f" {line.remaining_mg} mg remaining",
                    details={
                        "line_id": line_id,
                        "remaining_mg": line.remaining_mg,
                        "received_mg": received_mg,
                    },
                )
            if line.expected_unit_cost_cents_per_kg is not None and not allow_cost_variance:
                expected = (
                    received_mg * line.expected_unit_cost_cents_per_kg + 500_000
                ) // 1_000_000
                if cost > 3 * expected + 100:
                    raise ConflictError(
                        f"line {line_id}: actual cost {cost} is over 3x the"
                        f" expected {expected} cents; pass allow_cost_variance"
                        " with a note if this is real",
                        details={
                            "line_id": line_id,
                            "expected_cents": expected,
                            "actual_cents": cost,
                        },
                    )
            planned.append((line, received_mg, cost, over))
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO goods_receipts (purchase_order_id, request_id, note,"
            " received_by, received_at) VALUES (?, ?, ?, ?, ?)",
            (order_id, request_id, note, actor, stamp),
        )
        receipt_id = int(cursor.lastrowid or 0)
        for line, received_mg, cost, over in planned:
            line_cursor = store.execute(
                "INSERT INTO goods_receipt_lines (receipt_id, purchase_order_line_id,"
                " received_mg, actual_cost_cents, over_receipt)"
                " VALUES (?, ?, ?, ?, ?)",
                (receipt_id, line.id, received_mg, cost, int(over)),
            )
            receipt_line_id = int(line_cursor.lastrowid or 0)
            movement = receive_purchase(
                store,
                line.material_id,
                amount_mg=received_mg,
                total_cost_cents=cost,
                actor=actor,
                source_type="goods_receipt_line",
                source_id=receipt_line_id,
                note=f"purchase order {order_id}",
            )
            store.execute(
                "UPDATE goods_receipt_lines SET stock_movement_id = ? WHERE id = ?",
                (movement.id, receipt_line_id),
            )
        store.audit(
            actor=actor,
            action="po.goods_received",
            entity="purchase_order",
            entity_id=order_id,
            detail={"receipt_id": receipt_id, "lines": len(planned)},
        )
        _recompute_status(store, order_id)
        return get_receipt(store, receipt_id)
