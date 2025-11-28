"""Supplier price quotes: append-only history in cents per kilogram.

Split from :mod:`kilnkeeper.suppliers` (supplier records);
``suppliers`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ValidationError, require_actor
from kilnkeeper.materials import get_material
from kilnkeeper.query import get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_date


@dataclass(frozen=True)
class PriceQuote:
    id: int
    supplier_id: int
    material_id: int
    unit_cost_cents_per_kg: int
    min_quantity_mg: int
    quoted_on: str
    expires_on: str | None
    note: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "supplier_id": self.supplier_id,
            "material_id": self.material_id,
            "unit_cost_cents_per_kg": self.unit_cost_cents_per_kg,
            "min_quantity_mg": self.min_quantity_mg,
            "quoted_on": self.quoted_on,
            "expires_on": self.expires_on,
            "note": self.note,
        }


def _quote_from_row(row: sqlite3.Row) -> PriceQuote:
    return PriceQuote(
        id=int(row["id"]),
        supplier_id=int(row["supplier_id"]),
        material_id=int(row["material_id"]),
        unit_cost_cents_per_kg=int(row["unit_cost_cents_per_kg"]),
        min_quantity_mg=int(row["min_quantity_mg"]),
        quoted_on=str(row["quoted_on"]),
        expires_on=row["expires_on"],
        note=str(row["note"]),
    )


def record_quote(
    store: Store,
    supplier_id: int,
    material_id: int,
    *,
    unit_cost_cents_per_kg: int,
    actor: str,
    min_quantity_mg: int = 0,
    quoted_on: str | None = None,
    expires_on: str | None = None,
    note: str = "",
) -> PriceQuote:
    """Append a quote. Inactive suppliers and retired materials may still
    be quoted for history; only new commitments are blocked."""
    actor = require_actor(actor)
    if unit_cost_cents_per_kg < 0:
        raise ValidationError("unit cost must not be negative")
    if min_quantity_mg < 0:
        raise ValidationError("minimum quantity must not be negative")
    quoted = parse_date(quoted_on, field="quoted_on") if quoted_on else now_utc().date().isoformat()
    expires = parse_date(expires_on, field="expires_on") if expires_on is not None else None
    if expires is not None and expires < quoted:
        raise ValidationError("quote expiry must not precede the quoted date")
    with store.transaction():
        get_or_404(store, "supplier", supplier_id)
        get_material(store, material_id)
        cursor = store.execute(
            "INSERT INTO supplier_price_quotes (supplier_id, material_id,"
            " unit_cost_cents_per_kg, min_quantity_mg, quoted_on, expires_on, note,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                supplier_id,
                material_id,
                unit_cost_cents_per_kg,
                min_quantity_mg,
                quoted,
                expires,
                note,
                actor,
                format_instant(now_utc()),
            ),
        )
        quote_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="supplier.quote_recorded",
            entity="supplier",
            entity_id=supplier_id,
            detail={"quote_id": quote_id, "material_id": material_id},
        )
        row = store.one("SELECT * FROM supplier_price_quotes WHERE id = ?", (quote_id,))
        assert row is not None
        return _quote_from_row(row)


def list_quotes(
    store: Store,
    *,
    supplier_id: int | None = None,
    material_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[PriceQuote]:
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        "SELECT * FROM supplier_price_quotes"
        " WHERE (? IS NULL OR supplier_id = ?) AND (? IS NULL OR material_id = ?)"
        f" ORDER BY quoted_on DESC, id DESC{page}",
        [supplier_id, supplier_id, material_id, material_id, *page_params],
    )
    return [_quote_from_row(row) for row in rows]


def latest_quote(
    store: Store,
    supplier_id: int,
    material_id: int,
    *,
    on: str | None = None,
    quantity_mg: int | None = None,
) -> PriceQuote | None:
    """Newest quote on or before ``on`` that has not expired by then.
    With ``quantity_mg``, only quotes whose minimum the quantity meets."""
    day = on or now_utc().date().isoformat()
    row = store.one(
        "SELECT * FROM supplier_price_quotes WHERE supplier_id = ? AND material_id = ?"
        " AND quoted_on <= ? AND (expires_on IS NULL OR expires_on >= ?)"
        " AND (? IS NULL OR min_quantity_mg <= ?)"
        " ORDER BY quoted_on DESC, id DESC LIMIT 1",
        (supplier_id, material_id, day, day, quantity_mg, quantity_mg),
    )
    return None if row is None else _quote_from_row(row)


@dataclass(frozen=True)
class PricePoint:
    kind: str  # quote | expected | actual
    on: str
    supplier_id: int
    unit_cost_cents_per_kg: int
    change_bps: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "on": self.on,
            "supplier_id": self.supplier_id,
            "unit_cost_cents_per_kg": self.unit_cost_cents_per_kg,
            "change_bps": self.change_bps,
        }


def price_history(
    store: Store, material_id: int, *, supplier_id: int | None = None, limit: int = 500
) -> list[PricePoint]:
    """Quotes, order expectations and actual receipt costs for one
    material, oldest first, each with its change vs the previous point
    of the same kind from the same supplier, in basis points. At most
    ``limit`` most recent points are returned."""
    if not 1 <= limit <= 5000:
        raise ValidationError("limit must be between 1 and 5000")
    get_material(store, material_id)
    points: list[tuple[str, str, int, int]] = []
    for row in store.all(
        "SELECT quoted_on AS on_day, supplier_id, unit_cost_cents_per_kg AS unit"
        " FROM supplier_price_quotes WHERE material_id = ?"
        " AND (? IS NULL OR supplier_id = ?)",
        (material_id, supplier_id, supplier_id),
    ):
        points.append(("quote", str(row["on_day"]), int(row["supplier_id"]), int(row["unit"])))
    for row in store.all(
        "SELECT substr(o.created_at, 1, 10) AS on_day, o.supplier_id,"
        " l.expected_unit_cost_cents_per_kg AS unit"
        " FROM purchase_order_lines l JOIN purchase_orders o"
        "   ON o.id = l.purchase_order_id"
        " WHERE l.material_id = ? AND l.expected_unit_cost_cents_per_kg IS NOT NULL"
        " AND (? IS NULL OR o.supplier_id = ?)",
        (material_id, supplier_id, supplier_id),
    ):
        points.append(("expected", str(row["on_day"]), int(row["supplier_id"]), int(row["unit"])))
    for row in store.all(
        "SELECT substr(g.received_at, 1, 10) AS on_day, o.supplier_id,"
        " (r.actual_cost_cents * 1000000 + r.received_mg / 2) / r.received_mg AS unit"
        " FROM goods_receipt_lines r"
        " JOIN purchase_order_lines l ON l.id = r.purchase_order_line_id"
        " JOIN purchase_orders o ON o.id = l.purchase_order_id"
        " JOIN goods_receipts g ON g.id = r.receipt_id"
        " WHERE l.material_id = ? AND (? IS NULL OR o.supplier_id = ?)",
        (material_id, supplier_id, supplier_id),
    ):
        points.append(("actual", str(row["on_day"]), int(row["supplier_id"]), int(row["unit"])))
    points.sort(key=lambda point: (point[1], point[0]))
    points = points[-limit:]
    previous: dict[tuple[str, int], int] = {}
    history: list[PricePoint] = []
    for kind, on_day, point_supplier, unit in points:
        before = previous.get((kind, point_supplier))
        change = None
        if before:
            change = round((unit - before) * 10_000 / before)
        previous[(kind, point_supplier)] = unit
        history.append(
            PricePoint(
                kind=kind,
                on=on_day,
                supplier_id=point_supplier,
                unit_cost_cents_per_kg=unit,
                change_bps=change,
            )
        )
    return history
