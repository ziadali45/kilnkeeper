"""Procurement: spend, open orders and reorder needs.

Spend is actual receipt cost in the period, by supplier, with the
expected cost of what was received beside it so variance is visible.
Ad-hoc purchases (no purchase order) are reported separately, never
blended into a supplier. Open orders age from placement; reorder
needs are net of stock already on order.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.reports.period import Period, report_envelope
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def procurement_report(
    store: Store, period: Period, *, now: datetime | None = None
) -> dict[str, object]:
    bounds = {
        "period_start": format_instant(period.start),
        "period_end": format_instant(period.end),
    }
    supplier_rows = store.all(
        "SELECT s.id AS supplier_id, s.name AS supplier_name,"
        " COUNT(DISTINCT g.id) AS receipts,"
        " SUM(r.actual_cost_cents) AS spend_cents,"
        " SUM(CASE WHEN l.expected_unit_cost_cents_per_kg IS NULL THEN 0"
        "     ELSE (r.received_mg * l.expected_unit_cost_cents_per_kg + 500000)"
        "          / 1000000 END) AS expected_cents"
        " FROM goods_receipt_lines r"
        " JOIN goods_receipts g ON g.id = r.receipt_id"
        " JOIN purchase_order_lines l ON l.id = r.purchase_order_line_id"
        " JOIN purchase_orders o ON o.id = l.purchase_order_id"
        " JOIN suppliers s ON s.id = o.supplier_id"
        " WHERE g.received_at >= :period_start AND g.received_at < :period_end"
        " GROUP BY s.id ORDER BY spend_cents DESC, s.id",
        bounds,
    )
    adhoc = store.one(
        "SELECT COUNT(*) AS purchases, COALESCE(SUM(value_cents), 0) AS spend_cents"
        " FROM stock_movements WHERE kind = 'purchase' AND source_type IS NULL"
        " AND created_at >= :period_start AND created_at < :period_end",
        bounds,
    )
    envelope = report_envelope("procurement", period, now=now)
    envelope["suppliers"] = [
        {
            "supplier_id": int(row["supplier_id"]),
            "supplier_name": str(row["supplier_name"]),
            "receipts": int(row["receipts"]),
            "spend_cents": int(row["spend_cents"]),
            "expected_cents": int(row["expected_cents"]),
            "variance_cents": int(row["spend_cents"]) - int(row["expected_cents"]),
        }
        for row in supplier_rows
    ]
    envelope["adhoc_purchases"] = {
        "purchases": int(adhoc["purchases"]) if adhoc is not None else 0,
        "spend_cents": int(adhoc["spend_cents"]) if adhoc is not None else 0,
    }
    envelope["total_spend_cents"] = sum(int(row["spend_cents"]) for row in supplier_rows) + (
        int(adhoc["spend_cents"]) if adhoc is not None else 0
    )
    return envelope


def open_orders_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    moment = now or now_utc()
    rows = store.all(
        "SELECT o.id, o.supplier_id, s.name AS supplier_name, o.status,"
        " o.expected_on, o.placed_at,"
        " SUM(l.ordered_mg) AS ordered_mg,"
        " COALESCE(SUM(r.received_mg), 0) AS received_mg"
        " FROM purchase_orders o"
        " JOIN suppliers s ON s.id = o.supplier_id"
        " JOIN purchase_order_lines l ON l.purchase_order_id = o.id"
        "   AND l.cancelled_at IS NULL"
        " LEFT JOIN (SELECT purchase_order_line_id, SUM(received_mg) AS received_mg"
        "            FROM goods_receipt_lines GROUP BY purchase_order_line_id) r"
        "   ON r.purchase_order_line_id = l.id"
        " WHERE o.status IN ('placed', 'partially_received')"
        " GROUP BY o.id ORDER BY o.placed_at, o.id"
    )
    orders = []
    for row in rows:
        expected_on = row["expected_on"]
        orders.append(
            {
                "id": int(row["id"]),
                "supplier_id": int(row["supplier_id"]),
                "supplier_name": str(row["supplier_name"]),
                "status": str(row["status"]),
                "expected_on": expected_on,
                "placed_at": row["placed_at"],
                "ordered_mg": int(row["ordered_mg"]),
                "received_mg": int(row["received_mg"]),
                "overdue": bool(expected_on and str(expected_on) < moment.date().isoformat()),
            }
        )
    return {
        "report": "open_orders",
        "as_of": format_instant(moment),
        "orders": orders,
        "overdue_count": sum(1 for order in orders if order["overdue"]),
    }


def reorder_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    """Materials at/below reorder threshold, net of stock on order,
    with the cheapest current quote as the suggested source."""
    moment = now or now_utc()
    rows = store.all(
        "SELECT m.id, m.name, m.reorder_threshold_mg,"
        " COALESCE(SUM(sm.amount_mg), 0) AS on_hand_mg"
        " FROM materials m"
        " LEFT JOIN stock_movements sm ON sm.material_id = m.id"
        " WHERE m.status = 'active' AND m.reorder_threshold_mg > 0"
        " GROUP BY m.id"
        " HAVING on_hand_mg <= m.reorder_threshold_mg"
        " ORDER BY m.name COLLATE NOCASE, m.id"
    )
    ids = [int(row["id"]) for row in rows]
    pending_by: dict[int, int] = {}
    quotes_by: dict[int, list[object]] = {}
    if ids:
        marks = ", ".join("?" for _ in ids)
        for prow in store.all(
            "SELECT l.material_id,"
            " COALESCE(SUM(l.ordered_mg - COALESCE(r.received_mg, 0)), 0) AS pending_mg"
            " FROM purchase_order_lines l"
            " JOIN purchase_orders o ON o.id = l.purchase_order_id"
            " LEFT JOIN (SELECT purchase_order_line_id,"
            "            SUM(received_mg) AS received_mg"
            "            FROM goods_receipt_lines GROUP BY purchase_order_line_id) r"
            "   ON r.purchase_order_line_id = l.id"
            f" WHERE l.material_id IN ({marks}) AND l.cancelled_at IS NULL"
            "   AND o.status IN ('placed', 'partially_received')"
            "   AND l.ordered_mg > COALESCE(r.received_mg, 0)"
            " GROUP BY l.material_id",
            tuple(ids),
        ):
            pending_by[int(prow["material_id"])] = int(prow["pending_mg"])
        today = moment.date().isoformat()
        for qrow in store.all(
            "SELECT q.material_id, q.supplier_id, s.name AS supplier_name,"
            " q.unit_cost_cents_per_kg, q.min_quantity_mg"
            " FROM supplier_price_quotes q"
            " JOIN suppliers s ON s.id = q.supplier_id AND s.status = 'active'"
            f" WHERE q.material_id IN ({marks}) AND q.quoted_on <= ?"
            "   AND (q.expires_on IS NULL OR q.expires_on >= ?)"
            " ORDER BY q.unit_cost_cents_per_kg, q.id DESC",
            (*ids, today, today),
        ):
            quotes_by.setdefault(int(qrow["material_id"]), []).append(qrow)
    materials = []
    for row in rows:
        material_id = int(row["id"])
        on_order = pending_by.get(material_id, 0)
        on_hand = int(row["on_hand_mg"])
        threshold = int(row["reorder_threshold_mg"])
        shortfall = max(0, threshold - on_hand - on_order)
        quote = next(
            (
                q
                for q in quotes_by.get(material_id, [])
                if int(q["min_quantity_mg"]) <= max(shortfall, threshold)  # type: ignore[index]
            ),
            None,
        )
        materials.append(
            {
                "material_id": material_id,
                "material_name": str(row["name"]),
                "on_hand_mg": on_hand,
                "reorder_threshold_mg": threshold,
                "on_order_mg": on_order,
                "shortfall_mg": shortfall,
                "suggested_supplier_id": (int(quote["supplier_id"]) if quote is not None else None),  # type: ignore[index]
                "suggested_supplier_name": (
                    str(quote["supplier_name"]) if quote is not None else None  # type: ignore[index]
                ),
                "suggested_unit_cost_cents_per_kg": (
                    int(quote["unit_cost_cents_per_kg"]) if quote is not None else None  # type: ignore[index]
                ),
            }
        )
    return {
        "report": "reorder",
        "as_of": format_instant(moment),
        "materials": materials,
    }
