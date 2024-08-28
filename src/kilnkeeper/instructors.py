"""Class instructors: who teaches, and whether they still do.

An instructor may or may not be a studio member; pay is recorded in its
own ledger (see :mod:`kilnkeeper.class_pay`) because it is money out,
not a member charge. Email is the natural key and is unique.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import clean_email, clean_name, get_member
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = ("active", "inactive")


@dataclass(frozen=True)
class Instructor:
    id: int
    member_id: int | None
    name: str
    email: str
    hourly_pay_cents: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "name": self.name,
            "email": self.email,
            "hourly_pay_cents": self.hourly_pay_cents,
            "hourly_pay": format_cents(self.hourly_pay_cents),
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> Instructor:
    return Instructor(
        id=int(row["id"]),
        member_id=row["member_id"],
        name=str(row["name"]),
        email=str(row["email"]),
        hourly_pay_cents=int(row["hourly_pay_cents"]),
        status=str(row["status"]),
    )


def get_instructor(store: Store, instructor_id: int) -> Instructor:
    return _from_row(get_or_404(store, "instructor", instructor_id))


def create_instructor(
    store: Store,
    *,
    name: str,
    email: str,
    actor: str,
    member_id: int | None = None,
    hourly_pay_cents: int = 0,
) -> Instructor:
    actor = require_actor(actor)
    cleaned_name = clean_name(name)
    cleaned_email = clean_email(email)
    if hourly_pay_cents < 0:
        raise ValidationError("hourly pay must not be negative")
    stamp = format_instant(now_utc())
    with store.transaction():
        if member_id is not None:
            get_member(store, member_id)
        existing = store.one("SELECT id FROM instructors WHERE email = ?", (cleaned_email,))
        if existing is not None:
            raise ConflictError(
                f"an instructor with email {cleaned_email} already exists",
                details={"instructor_id": int(existing["id"])},
            )
        cursor = store.execute(
            "INSERT INTO instructors (member_id, name, email, hourly_pay_cents,"
            " status, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (member_id, cleaned_name, cleaned_email, hourly_pay_cents, stamp, stamp),
        )
        instructor_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="instructor.created",
            entity="instructor",
            entity_id=instructor_id,
            detail={"email": cleaned_email, "member_id": member_id},
        )
        return get_instructor(store, instructor_id)


def set_instructor_status(
    store: Store, instructor_id: int, status: str, *, actor: str
) -> Instructor:
    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        instructor = get_instructor(store, instructor_id)
        if instructor.status == status:
            raise ConflictError(f"instructor {instructor_id} is already {status}")
        store.execute(
            "UPDATE instructors SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), instructor_id),
        )
        store.audit(
            actor=actor,
            action="instructor.status_changed",
            entity="instructor",
            entity_id=instructor_id,
            detail={"from": instructor.status, "to": status},
        )
        return get_instructor(store, instructor_id)


def list_instructors(
    store: Store,
    *,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Instructor]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM instructors{builder.where()} ORDER BY name COLLATE NOCASE, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
