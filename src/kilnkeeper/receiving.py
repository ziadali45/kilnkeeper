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

from kilnkeeper.errors import ConflictError
from kilnkeeper.purchase_orders import get_purchase_order
from kilnkeeper.store import Store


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
        "SELECT id FROM goods_receipts WHERE purchase_order_id = ? ORDER BY id",
        (order_id,),
    )
    return [get_receipt(store, int(row["id"])) for row in rows]
