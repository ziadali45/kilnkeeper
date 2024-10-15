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
from kilnkeeper.members import clean_email
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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
