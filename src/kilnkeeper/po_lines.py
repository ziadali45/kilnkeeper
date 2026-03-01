"""Purchase order lines: add and remove draft lines.

Split from :mod:`kilnkeeper.purchase_orders` (order lifecycle);
``purchase_orders`` re-exports these names. Expected unit costs
snapshot the supplier's latest quote at line creation.
"""

from __future__ import annotations

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.materials import get_material
from kilnkeeper.po_model import PurchaseOrderLine, get_line, get_purchase_order
from kilnkeeper.store import Store
from kilnkeeper.suppliers import latest_quote
from kilnkeeper.timewin import format_instant, now_utc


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
