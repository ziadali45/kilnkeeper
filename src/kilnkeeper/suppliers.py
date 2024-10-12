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
from kilnkeeper.query import get_or_404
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
