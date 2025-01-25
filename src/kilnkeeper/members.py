"""Members: the people who throw, glaze and pay for firings.

A member is never deleted — pieces, bookings and charges keep pointing at
them — so leaving the studio is a status change, not a removal. Email is
the natural unique key and is stored lower-cased; a duplicate email is a
conflict, reported with the existing member's id so the desk can find them.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = ("active", "paused", "left")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Member:
    id: int
    name: str
    email: str
    phone: str | None
    status: str
    joined_on: str
    notes: str
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "phone": self.phone,
            "status": self.status,
            "joined_on": self.joined_on,
            "notes": self.notes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _from_row(row: sqlite3.Row) -> Member:
    return Member(
        id=int(row["id"]),
        name=str(row["name"]),
        email=str(row["email"]),
        phone=row["phone"],
        status=str(row["status"]),
        joined_on=str(row["joined_on"]),
        notes=str(row["notes"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def clean_email(raw: str) -> str:
    email = raw.strip().lower()
    if not _EMAIL_RE.match(email):
        raise ValidationError(f"email is not a valid address: {raw!r}")
    return email


def clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ValidationError("member name must not be blank")
    if len(name) > 120:
        raise ValidationError("member name must be at most 120 characters")
    return name


def get_member(store: Store, member_id: int) -> Member:
    return _from_row(get_or_404(store, "member", member_id))


def find_member_by_email(store: Store, email: str) -> Member | None:
    row = store.one("SELECT * FROM members WHERE email = ?", (clean_email(email),))
    return None if row is None else _from_row(row)


def create_member(
    store: Store,
    *,
    name: str,
    email: str,
    actor: str,
    phone: str | None = None,
    joined_on: date | None = None,
    notes: str = "",
    audit_detail: dict[str, object] | None = None,
) -> Member:
    actor = require_actor(actor)
    cleaned_name = clean_name(name)
    cleaned_email = clean_email(email)
    joined = (joined_on or now_utc().date()).isoformat()
    stamp = format_instant(now_utc())
    with store.transaction():
        existing = find_member_by_email(store, cleaned_email)
        if existing is not None:
            raise ConflictError(
                f"a member with email {cleaned_email} already exists",
                details={"member_id": existing.id},
            )
        cursor = store.execute(
            "INSERT INTO members (name, email, phone, status, joined_on, notes,"
            " created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?, ?, ?)",
            (cleaned_name, cleaned_email, phone, joined, notes, stamp, stamp),
        )
        member_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="member.created",
            entity="member",
            entity_id=member_id,
            detail={"email": cleaned_email, **(audit_detail or {})},
        )
        return get_member(store, member_id)


def set_member_status(
    store: Store,
    member_id: int,
    status: str,
    *,
    actor: str,
    audit_detail: dict[str, object] | None = None,
) -> Member:
    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        member = get_member(store, member_id)
        if member.status == status:
            return member
        store.execute(
            "UPDATE members SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), member_id),
        )
        store.audit(
            actor=actor,
            action="member.status_changed",
            entity="member",
            entity_id=member_id,
            detail={"from": member.status, "to": status, **(audit_detail or {})},
        )
        return get_member(store, member_id)


def update_member_contact(
    store: Store,
    member_id: int,
    *,
    actor: str,
    name: str | None = None,
    phone: str | None = None,
    notes: str | None = None,
    audit_detail: dict[str, object] | None = None,
) -> Member:
    actor = require_actor(actor)
    if name is None and phone is None and notes is None:
        raise ValidationError("nothing to update: pass name, phone or notes")
    with store.transaction():
        member = get_member(store, member_id)
        store.execute(
            "UPDATE members SET name = ?, phone = ?, notes = ?, updated_at = ? WHERE id = ?",
            (
                clean_name(name) if name is not None else member.name,
                (phone.strip() or None) if phone is not None else member.phone,
                notes if notes is not None else member.notes,
                format_instant(now_utc()),
                member_id,
            ),
        )
        store.audit(
            actor=actor,
            action="member.updated",
            entity="member",
            entity_id=member_id,
            detail=audit_detail,
        )
        return get_member(store, member_id)


def list_members(
    store: Store,
    *,
    status: str | None = None,
    search: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Member]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    if search:
        pattern = "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        builder.raw("(name LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\')", pattern, pattern)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM members{builder.where()} ORDER BY name COLLATE NOCASE, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
