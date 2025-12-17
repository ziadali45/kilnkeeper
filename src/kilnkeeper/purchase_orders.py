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

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.materials import get_material
from kilnkeeper.po_model import (
    OPEN_STATUSES,
    STATUSES,
    PurchaseOrder,
    PurchaseOrderLine,
    get_line,
    get_purchase_order,
    list_lines,
    list_purchase_orders,
)
from kilnkeeper.po_totals import OrderTotals as OrderTotals  # re-export
from kilnkeeper.po_totals import on_order_mg as on_order_mg  # re-export
from kilnkeeper.po_totals import order_totals as order_totals  # re-export
from kilnkeeper.store import Store
from kilnkeeper.suppliers import get_supplier, latest_quote
from kilnkeeper.timewin import format_instant, now_utc, parse_date

__all__ = [
    "OPEN_STATUSES",
    "STATUSES",
    "OrderTotals",
    "PurchaseOrder",
    "PurchaseOrderLine",
    "add_line",
    "cancel_line",
    "cancel_order",
    "close_short",
    "create_purchase_order",
    "get_line",
    "get_purchase_order",
    "list_lines",
    "list_purchase_orders",
    "on_order_mg",
    "order_totals",
    "place_order",
    "remove_line",
    "update_draft_order",
]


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
