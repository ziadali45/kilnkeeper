"""Purchase order records: header and line shapes plus lookups.

The lifecycle rules (create, place, cancel, receive) live in
:mod:`kilnkeeper.purchase_orders` and :mod:`kilnkeeper.receiving`;
this module is the shared record layer both sides read through, so
neither needs to import the other for a row shape.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import NotFoundError
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

STATUSES = ("draft", "placed", "partially_received", "received", "cancelled")
OPEN_STATUSES = ("placed", "partially_received")


@dataclass(frozen=True)
class PurchaseOrder:
    id: int
    supplier_id: int
    status: str
    expected_on: str | None
    notes: str
    placed_at: str | None
    cancelled_at: str | None
    cancel_reason: str | None
    closed_short_at: str | None
    close_short_reason: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "supplier_id": self.supplier_id,
            "status": self.status,
            "expected_on": self.expected_on,
            "notes": self.notes,
            "placed_at": self.placed_at,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
            "closed_short_at": self.closed_short_at,
            "close_short_reason": self.close_short_reason,
        }


def order_from_row(row: sqlite3.Row) -> PurchaseOrder:
    return PurchaseOrder(
        id=int(row["id"]),
        supplier_id=int(row["supplier_id"]),
        status=str(row["status"]),
        expected_on=row["expected_on"],
        notes=str(row["notes"]),
        placed_at=row["placed_at"],
        cancelled_at=row["cancelled_at"],
        cancel_reason=row["cancel_reason"],
        closed_short_at=row["closed_short_at"],
        close_short_reason=row["close_short_reason"],
    )


def get_purchase_order(store: Store, order_id: int) -> PurchaseOrder:
    return order_from_row(get_or_404(store, "purchase order", order_id))


def list_purchase_orders(
    store: Store,
    *,
    status: str | None = None,
    supplier_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[PurchaseOrder]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    if supplier_id is not None:
        builder = builder.eq("supplier_id", supplier_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM purchase_orders{builder.where()} ORDER BY id DESC{page}",
        [*builder.params, *page_params],
    )
    return [order_from_row(row) for row in rows]


@dataclass(frozen=True)
class PurchaseOrderLine:
    id: int
    purchase_order_id: int
    material_id: int
    ordered_mg: int
    received_mg: int
    expected_unit_cost_cents_per_kg: int | None
    note: str
    cancelled_at: str | None
    cancel_reason: str | None

    @property
    def remaining_mg(self) -> int:
        return max(0, self.ordered_mg - self.received_mg)

    @property
    def expected_cents(self) -> int | None:
        if self.expected_unit_cost_cents_per_kg is None:
            return None
        # Half-up: (mg * cents-per-kg) / 1e6 mg-per-kg.
        return (self.ordered_mg * self.expected_unit_cost_cents_per_kg + 500_000) // 1_000_000

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "purchase_order_id": self.purchase_order_id,
            "material_id": self.material_id,
            "ordered_mg": self.ordered_mg,
            "received_mg": self.received_mg,
            "remaining_mg": self.remaining_mg,
            "expected_unit_cost_cents_per_kg": self.expected_unit_cost_cents_per_kg,
            "expected_cents": self.expected_cents,
            "note": self.note,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
        }


_LINE_SELECT = (
    "SELECT l.*, COALESCE(SUM(r.received_mg), 0) AS received_mg"
    " FROM purchase_order_lines l"
    " LEFT JOIN goods_receipt_lines r ON r.purchase_order_line_id = l.id"
)


def line_from_row(row: sqlite3.Row) -> PurchaseOrderLine:
    return PurchaseOrderLine(
        id=int(row["id"]),
        purchase_order_id=int(row["purchase_order_id"]),
        material_id=int(row["material_id"]),
        ordered_mg=int(row["ordered_mg"]),
        received_mg=int(row["received_mg"]),
        expected_unit_cost_cents_per_kg=row["expected_unit_cost_cents_per_kg"],
        note=str(row["note"]),
        cancelled_at=row["cancelled_at"],
        cancel_reason=row["cancel_reason"],
    )


def get_line(store: Store, line_id: int) -> PurchaseOrderLine:
    row = store.one(f"{_LINE_SELECT} WHERE l.id = ? GROUP BY l.id", (line_id,))
    if row is None:
        raise NotFoundError(
            f"no purchase order line with id {line_id}", details={"line_id": line_id}
        )
    return line_from_row(row)


def list_lines(store: Store, order_id: int) -> list[PurchaseOrderLine]:
    get_purchase_order(store, order_id)
    rows = store.all(
        f"{_LINE_SELECT} WHERE l.purchase_order_id = ? GROUP BY l.id ORDER BY l.id",
        (order_id,),
    )
    return [line_from_row(row) for row in rows]
