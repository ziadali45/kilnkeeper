"""Material suppliers and their price quotes.

A supplier is never deleted — purchase orders and quotes keep pointing
at them — so leaving the studio's books is a status change. Names are
unique case-insensitively; a clash reports the existing supplier's id.
Quotes are append-only history in integer cents per kilogram.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.materials import get_material
from kilnkeeper.members import clean_email
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_date

STATUSES = ("active", "inactive")


@dataclass(frozen=True)
class Supplier:
    id: int
    name: str
    contact_name: str
    email: str | None
    phone: str
    lead_time_days: int
    payment_terms_days: int
    notes: str
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "contact_name": self.contact_name,
            "email": self.email,
            "phone": self.phone,
            "lead_time_days": self.lead_time_days,
            "payment_terms_days": self.payment_terms_days,
            "notes": self.notes,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> Supplier:
    return Supplier(
        id=int(row["id"]),
        name=str(row["name"]),
        contact_name=str(row["contact_name"]),
        email=row["email"],
        phone=str(row["phone"]),
        lead_time_days=int(row["lead_time_days"]),
        payment_terms_days=int(row["payment_terms_days"]),
        notes=str(row["notes"]),
        status=str(row["status"]),
    )


def get_supplier(store: Store, supplier_id: int) -> Supplier:
    return _from_row(get_or_404(store, "supplier", supplier_id))


def _clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ValidationError("supplier name must not be blank")
    if len(name) > 120:
        raise ValidationError("supplier name must be at most 120 characters")
    return name


def create_supplier(
    store: Store,
    *,
    name: str,
    actor: str,
    contact_name: str = "",
    email: str | None = None,
    phone: str = "",
    lead_time_days: int = 0,
    payment_terms_days: int = 0,
    notes: str = "",
) -> Supplier:
    actor = require_actor(actor)
    cleaned = _clean_name(name)
    cleaned_email = clean_email(email) if email else None
    if lead_time_days < 0 or payment_terms_days < 0:
        raise ValidationError("lead time and payment terms must not be negative")
    stamp = format_instant(now_utc())
    with store.transaction():
        existing = store.one("SELECT id FROM suppliers WHERE name = ? COLLATE NOCASE", (cleaned,))
        if existing is not None:
            raise ConflictError(
                f"a supplier named {cleaned!r} already exists",
                details={"supplier_id": int(existing["id"])},
            )
        cursor = store.execute(
            "INSERT INTO suppliers (name, contact_name, email, phone, lead_time_days,"
            " payment_terms_days, notes, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (
                cleaned,
                contact_name.strip(),
                cleaned_email,
                phone.strip(),
                lead_time_days,
                payment_terms_days,
                notes,
                stamp,
                stamp,
            ),
        )
        supplier_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="supplier.created",
            entity="supplier",
            entity_id=supplier_id,
            detail={"name": cleaned},
        )
        return get_supplier(store, supplier_id)


def list_suppliers(
    store: Store,
    *,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Supplier]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM suppliers{builder.where()} ORDER BY name COLLATE NOCASE, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def update_supplier(
    store: Store,
    supplier_id: int,
    *,
    actor: str,
    name: str | None = None,
    contact_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    lead_time_days: int | None = None,
    payment_terms_days: int | None = None,
    notes: str | None = None,
) -> Supplier:
    actor = require_actor(actor)
    with store.transaction():
        current = get_supplier(store, supplier_id)
        cleaned_name = _clean_name(name) if name is not None else current.name
        if cleaned_name.lower() != current.name.lower():
            clash = store.one(
                "SELECT id FROM suppliers WHERE name = ? COLLATE NOCASE AND id != ?",
                (cleaned_name, supplier_id),
            )
            if clash is not None:
                raise ConflictError(
                    f"a supplier named {cleaned_name!r} already exists",
                    details={"supplier_id": int(clash["id"])},
                )
        lead = current.lead_time_days if lead_time_days is None else lead_time_days
        terms = current.payment_terms_days if payment_terms_days is None else payment_terms_days
        if lead < 0 or terms < 0:
            raise ValidationError("lead time and payment terms must not be negative")
        store.execute(
            "UPDATE suppliers SET name = ?, contact_name = ?, email = ?, phone = ?,"
            " lead_time_days = ?, payment_terms_days = ?, notes = ?, updated_at = ?"
            " WHERE id = ?",
            (
                cleaned_name,
                current.contact_name if contact_name is None else contact_name.strip(),
                current.email if email is None else (clean_email(email) if email else None),
                current.phone if phone is None else phone.strip(),
                lead,
                terms,
                current.notes if notes is None else notes,
                format_instant(now_utc()),
                supplier_id,
            ),
        )
        store.audit(
            actor=actor,
            action="supplier.updated",
            entity="supplier",
            entity_id=supplier_id,
            detail={"name": cleaned_name},
        )
        return get_supplier(store, supplier_id)


def _set_status(store: Store, supplier_id: int, status: str, *, actor: str) -> Supplier:
    actor = require_actor(actor)
    with store.transaction():
        current = get_supplier(store, supplier_id)
        if current.status == status:
            return current
        store.execute(
            "UPDATE suppliers SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), supplier_id),
        )
        store.audit(
            actor=actor,
            action=f"supplier.{'deactivated' if status == 'inactive' else 'reactivated'}",
            entity="supplier",
            entity_id=supplier_id,
            detail={},
        )
        return get_supplier(store, supplier_id)


def deactivate_supplier(store: Store, supplier_id: int, *, actor: str) -> Supplier:
    """Idempotent: deactivating an inactive supplier changes nothing."""
    return _set_status(store, supplier_id, "inactive", actor=actor)


def reactivate_supplier(store: Store, supplier_id: int, *, actor: str) -> Supplier:
    return _set_status(store, supplier_id, "active", actor=actor)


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
        get_supplier(store, supplier_id)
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
