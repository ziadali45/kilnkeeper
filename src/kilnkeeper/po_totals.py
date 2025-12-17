"""Purchase order totals: expected vs actual, on-order quantity.

Split from :mod:`kilnkeeper.purchase_orders` (order lifecycle);
``purchase_orders`` re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass

from kilnkeeper.materials import get_material
from kilnkeeper.po_model import list_lines
from kilnkeeper.store import Store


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
