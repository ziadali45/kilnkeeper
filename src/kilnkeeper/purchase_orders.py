"""Purchase orders: ordering materials from suppliers.

Lifecycle: draft -> placed -> partially_received -> received, or
cancelled. Drafts are freely editable; once placed, the order is a
commitment — lines can only be cancelled (with a reason) or received
against. Received quantities are derived from goods receipts, and each
receipt line posts a sourced stock movement at actual cost, so stock
and order state can never disagree. Expected unit costs snapshot the
supplier's latest quote at line creation; actuals land on receipts.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.materials import get_material
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.suppliers import get_supplier, latest_quote
from kilnkeeper.timewin import format_instant, now_utc, parse_date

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


def _from_row(row: sqlite3.Row) -> PurchaseOrder:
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
    return _from_row(get_or_404(store, "purchase order", order_id))


def create_purchase_order(
    store: Store,
    supplier_id: int,
    *,
    actor: str,
    expected_on: str | None = None,
    notes: str = "",
) -> PurchaseOrder:
    actor = require_actor(actor)
    expected = parse_date(expected_on, field="expected_on") if expected_on else None
    stamp = format_instant(now_utc())
    with store.transaction():
        supplier = get_supplier(store, supplier_id)
        if supplier.status != "active":
            raise ConflictError(
                f"supplier {supplier_id} is inactive and cannot take new orders",
                details={"supplier_id": supplier_id, "status": supplier.status},
            )
        cursor = store.execute(
            "INSERT INTO purchase_orders (supplier_id, status, expected_on, notes,"
            " created_by, created_at, updated_at) VALUES (?, 'draft', ?, ?, ?, ?, ?)",
            (supplier_id, expected, notes, actor, stamp, stamp),
        )
        order_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="po.created",
            entity="purchase_order",
            entity_id=order_id,
            detail={"supplier_id": supplier_id},
        )
        return get_purchase_order(store, order_id)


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
    return [_from_row(row) for row in rows]


def update_draft_order(
    store: Store,
    order_id: int,
    *,
    actor: str,
    expected_on: str | None = None,
    clear_expected_on: bool = False,
    notes: str | None = None,
) -> PurchaseOrder:
    """Header edits are draft-only; a placed order is a commitment."""
    actor = require_actor(actor)
    with store.transaction():
        order = get_purchase_order(store, order_id)
        if order.status != "draft":
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; only drafts can be edited",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        new_expected = (
            None
            if clear_expected_on
            else (
                order.expected_on
                if expected_on is None
                else parse_date(expected_on, field="expected_on")
            )
        )
        store.execute(
            "UPDATE purchase_orders SET expected_on = ?, notes = ?, updated_at = ? WHERE id = ?",
            (
                new_expected,
                order.notes if notes is None else notes,
                format_instant(now_utc()),
                order_id,
            ),
        )
        store.audit(
            actor=actor,
            action="po.updated",
            entity="purchase_order",
            entity_id=order_id,
            detail={},
        )
        return get_purchase_order(store, order_id)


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


def _line_from_row(row: sqlite3.Row) -> PurchaseOrderLine:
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
    return _line_from_row(row)


def list_lines(store: Store, order_id: int) -> list[PurchaseOrderLine]:
    get_purchase_order(store, order_id)
    rows = store.all(
        f"{_LINE_SELECT} WHERE l.purchase_order_id = ? GROUP BY l.id ORDER BY l.id",
        (order_id,),
    )
    return [_line_from_row(row) for row in rows]


def add_line(
    store: Store,
    order_id: int,
    material_id: int,
    *,
    ordered_mg: int,
    actor: str,
    expected_unit_cost_cents_per_kg: int | None = None,
    note: str = "",
) -> PurchaseOrderLine:
    """Draft-only. Expected cost defaults to the supplier's latest quote
    snapshot; duplicate material lines are allowed (split deliveries)."""
    actor = require_actor(actor)
    if ordered_mg <= 0:
        raise ValidationError("ordered quantity must be positive")
    if expected_unit_cost_cents_per_kg is not None and expected_unit_cost_cents_per_kg < 0:
        raise ValidationError("expected unit cost must not be negative")
    with store.transaction():
        order = get_purchase_order(store, order_id)
        if order.status != "draft":
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; lines are draft-only",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        material = get_material(store, material_id)
        if material.status != "active":
            raise ConflictError(
                f"material {material_id} is {material.status} and cannot be ordered",
                details={"material_id": material_id, "status": material.status},
            )
        expected = expected_unit_cost_cents_per_kg
        if expected is None:
            quote = latest_quote(store, order.supplier_id, material_id, quantity_mg=ordered_mg)
            expected = None if quote is None else quote.unit_cost_cents_per_kg
        cursor = store.execute(
            "INSERT INTO purchase_order_lines (purchase_order_id, material_id, ordered_mg,"
            " expected_unit_cost_cents_per_kg, note, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                order_id,
                material_id,
                ordered_mg,
                expected,
                note,
                format_instant(now_utc()),
            ),
        )
        line_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="po.line_added",
            entity="purchase_order",
            entity_id=order_id,
            detail={"line_id": line_id, "material_id": material_id},
        )
        return get_line(store, line_id)


def remove_line(store: Store, order_id: int, line_id: int, *, actor: str) -> None:
    """Draft lines are hard-deleted (never committed); the audit row is
    the record. Placed lines are cancelled, never removed."""
    actor = require_actor(actor)
    with store.transaction():
        order = get_purchase_order(store, order_id)
        line = get_line(store, line_id)
        if line.purchase_order_id != order_id:
            raise NotFoundError(
                f"line {line_id} does not belong to purchase order {order_id}",
                details={"line_id": line_id, "purchase_order_id": order_id},
            )
        if order.status != "draft":
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; cancel the line instead",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        store.execute("DELETE FROM purchase_order_lines WHERE id = ?", (line_id,))
        store.audit(
            actor=actor,
            action="po.line_removed",
            entity="purchase_order",
            entity_id=order_id,
            detail={"line_id": line_id, "material_id": line.material_id},
        )


def _recompute_status(store: Store, order_id: int) -> str:
    """Derive status from lines/receipts; cancelled and draft are sticky."""
    order = get_purchase_order(store, order_id)
    if order.status in ("draft", "cancelled"):
        return order.status
    lines = list_lines(store, order_id)
    live = [line for line in lines if line.cancelled_at is None]
    if not live and (
        order.closed_short_at is not None or any(line.received_mg > 0 for line in lines)
    ):
        status = "received"
    elif not live:
        status = "cancelled"
    elif all(line.received_mg >= line.ordered_mg for line in live):
        status = "received"
    elif any(line.received_mg > 0 for line in lines):
        status = "partially_received"
    else:
        status = "placed"
    if status != order.status:
        stamp = format_instant(now_utc())
        if status == "cancelled":
            store.execute(
                "UPDATE purchase_orders SET status = ?, cancelled_at = ?,"
                " cancel_reason = COALESCE(cancel_reason, 'all lines cancelled'),"
                " updated_at = ? WHERE id = ?",
                (status, stamp, stamp, order_id),
            )
        else:
            store.execute(
                "UPDATE purchase_orders SET status = ?, updated_at = ? WHERE id = ?",
                (status, stamp, order_id),
            )
    return status


def place_order(store: Store, order_id: int, *, actor: str) -> PurchaseOrder:
    actor = require_actor(actor)
    with store.transaction():
        order = get_purchase_order(store, order_id)
        if order.status != "draft":
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; only drafts can be placed",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        lines = list_lines(store, order_id)
        if not lines:
            raise ConflictError(
                f"purchase order {order_id} has no lines to place",
                details={"purchase_order_id": order_id},
            )
        supplier = get_supplier(store, order.supplier_id)
        if supplier.status != "active":
            raise ConflictError(
                f"supplier {supplier.id} is inactive; the order cannot be placed",
                details={"supplier_id": supplier.id, "status": supplier.status},
            )
        for line in lines:
            material = get_material(store, line.material_id)
            if material.status != "active":
                raise ConflictError(
                    f"material {material.id} is {material.status}; remove its line before placing",
                    details={"material_id": material.id, "status": material.status},
                )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE purchase_orders SET status = 'placed', placed_at = ?, updated_at = ?"
            " WHERE id = ?",
            (stamp, stamp, order_id),
        )
        store.audit(
            actor=actor,
            action="po.placed",
            entity="purchase_order",
            entity_id=order_id,
            detail={"lines": len(lines)},
        )
        return get_purchase_order(store, order_id)


def cancel_order(store: Store, order_id: int, *, actor: str, reason: str) -> PurchaseOrder:
    """Cancel the unreceived remainder. Already-received stock stays;
    cancelling a fully received order is a conflict."""
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("cancelling an order requires a reason")
    with store.transaction():
        order = get_purchase_order(store, order_id)
        if order.status == "cancelled":
            return order
        if order.status == "received":
            raise ConflictError(
                f"purchase order {order_id} is fully received and cannot be cancelled",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE purchase_orders SET status = 'cancelled', cancelled_at = ?,"
            " cancel_reason = ?, updated_at = ? WHERE id = ?",
            (stamp, reason.strip(), stamp, order_id),
        )
        store.audit(
            actor=actor,
            action="po.cancelled",
            entity="purchase_order",
            entity_id=order_id,
            detail={"reason": reason.strip()},
        )
        return get_purchase_order(store, order_id)


def cancel_line(
    store: Store, order_id: int, line_id: int, *, actor: str, reason: str
) -> PurchaseOrderLine:
    """Cancel one placed line's remainder; received stock stays."""
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("cancelling a line requires a reason")
    with store.transaction():
        order = get_purchase_order(store, order_id)
        line = get_line(store, line_id)
        if line.purchase_order_id != order_id:
            raise NotFoundError(
                f"line {line_id} does not belong to purchase order {order_id}",
                details={"line_id": line_id, "purchase_order_id": order_id},
            )
        if line.cancelled_at is not None:
            return line
        if order.status in ("draft", "cancelled", "received"):
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; its lines cannot be cancelled",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE purchase_order_lines SET cancelled_at = ?, cancel_reason = ? WHERE id = ?",
            (stamp, reason.strip(), line_id),
        )
        store.audit(
            actor=actor,
            action="po.line_cancelled",
            entity="purchase_order",
            entity_id=order_id,
            detail={"line_id": line_id, "reason": reason.strip()},
        )
        _recompute_status(store, order_id)
        return get_line(store, line_id)


def close_short(store: Store, order_id: int, *, actor: str, reason: str) -> PurchaseOrder:
    """Accept a short delivery as final: remaining lines are cancelled
    with the reason and the order closes as received (closed_short)."""
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("closing short requires a reason")
    with store.transaction():
        order = get_purchase_order(store, order_id)
        if order.status not in OPEN_STATUSES:
            raise ConflictError(
                f"purchase order {order_id} is {order.status}; only open orders can close short",
                details={"purchase_order_id": order_id, "status": order.status},
            )
        if not any(line.received_mg > 0 for line in list_lines(store, order_id)):
            raise ConflictError(
                f"purchase order {order_id} has received nothing; cancel it instead",
                details={"purchase_order_id": order_id},
            )
        stamp = format_instant(now_utc())
        for line in list_lines(store, order_id):
            if line.cancelled_at is None and line.received_mg < line.ordered_mg:
                store.execute(
                    "UPDATE purchase_order_lines SET cancelled_at = ?,"
                    " cancel_reason = ? WHERE id = ?",
                    (stamp, reason.strip(), line.id),
                )
        store.execute(
            "UPDATE purchase_orders SET closed_short_at = ?, close_short_reason = ?,"
            " updated_at = ? WHERE id = ?",
            (stamp, reason.strip(), stamp, order_id),
        )
        store.audit(
            actor=actor,
            action="po.closed_short",
            entity="purchase_order",
            entity_id=order_id,
            detail={"reason": reason.strip()},
        )
        _recompute_status(store, order_id)
        return get_purchase_order(store, order_id)


@dataclass(frozen=True)
class OrderTotals:
    expected_cents: int
    expected_missing_lines: int
    received_cents: int
    variance_cents: int
    ordered_mg: int
    received_mg: int

    def to_dict(self) -> dict[str, object]:
        return {
            "expected_cents": self.expected_cents,
            "expected_missing_lines": self.expected_missing_lines,
            "received_cents": self.received_cents,
            "variance_cents": self.variance_cents,
            "ordered_mg": self.ordered_mg,
            "received_mg": self.received_mg,
        }


def order_totals(store: Store, order_id: int) -> OrderTotals:
    """Expected vs actual. Variance compares actual received cost with
    the expected cost of the quantity actually received."""
    lines = list_lines(store, order_id)
    row = store.one(
        "SELECT COALESCE(SUM(r.actual_cost_cents), 0) AS received_cents,"
        " COALESCE(SUM(CASE WHEN l.expected_unit_cost_cents_per_kg IS NOT NULL"
        " THEN r.actual_cost_cents ELSE 0 END), 0) AS comparable_cents"
        " FROM goods_receipt_lines r"
        " JOIN purchase_order_lines l ON l.id = r.purchase_order_line_id"
        " WHERE l.purchase_order_id = ?",
        (order_id,),
    )
    received_cents = int(row["received_cents"]) if row is not None else 0
    comparable_cents = int(row["comparable_cents"]) if row is not None else 0
    expected_cents = sum(line.expected_cents or 0 for line in lines)
    missing = sum(1 for line in lines if line.expected_cents is None)
    expected_for_received = sum(
        (line.received_mg * line.expected_unit_cost_cents_per_kg + 500_000) // 1_000_000
        for line in lines
        if line.expected_unit_cost_cents_per_kg is not None
    )
    return OrderTotals(
        expected_cents=expected_cents,
        expected_missing_lines=missing,
        received_cents=received_cents,
        variance_cents=comparable_cents - expected_for_received,
        ordered_mg=sum(line.ordered_mg for line in lines),
        received_mg=sum(line.received_mg for line in lines),
    )


def on_order_mg(store: Store, material_id: int) -> int:
    """Quantity still expected from open orders for one material."""
    get_material(store, material_id)
    row = store.one(
        "SELECT COALESCE(SUM(l.ordered_mg - COALESCE(r.received_mg, 0)), 0) AS pending"
        " FROM purchase_order_lines l"
        " JOIN purchase_orders o ON o.id = l.purchase_order_id"
        " LEFT JOIN (SELECT purchase_order_line_id, SUM(received_mg) AS received_mg"
        "            FROM goods_receipt_lines GROUP BY purchase_order_line_id) r"
        "   ON r.purchase_order_line_id = l.id"
        " WHERE l.material_id = ? AND l.cancelled_at IS NULL"
        "   AND o.status IN ('placed', 'partially_received')"
        "   AND l.ordered_mg > COALESCE(r.received_mg, 0)",
        (material_id,),
    )
    return int(row["pending"]) if row is not None else 0
