"""Staff: the people who run the studio, optionally linked to members."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

ROLES = ("desk", "technician", "instructor", "manager")
STATUSES = ("active", "inactive")


@dataclass(frozen=True)
class StaffMember:
    id: int
    name: str
    member_id: int | None
    role: str
    hourly_rate_cents: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "member_id": self.member_id,
            "role": self.role,
            "hourly_rate_cents": self.hourly_rate_cents,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> StaffMember:
    return StaffMember(
        id=int(row["id"]),
        name=str(row["name"]),
        member_id=row["member_id"],
        role=str(row["role"]),
        hourly_rate_cents=int(row["hourly_rate_cents"]),
        status=str(row["status"]),
    )


def get_staff(store: Store, staff_id: int) -> StaffMember:
    return _from_row(get_or_404(store, "staff", staff_id))


def list_staff(
    store: Store,
    *,
    status: str | None = None,
    role: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[StaffMember]:
    from kilnkeeper.query import ClauseBuilder, page_clause

    builder = ClauseBuilder().choice("status", status, STATUSES).choice("role", role, ROLES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM staff{builder.where()} ORDER BY name, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def add_staff(
    store: Store,
    *,
    name: str,
    role: str,
    hourly_rate_cents: int,
    actor: str,
    member_id: int | None = None,
) -> StaffMember:
    from kilnkeeper.errors import ValidationError, require_actor
    from kilnkeeper.members import get_member
    from kilnkeeper.timewin import format_instant, now_utc

    actor = require_actor(actor)
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError("staff need a name")
    if role not in ROLES:
        raise ValidationError(f"role must be one of {ROLES}, got {role!r}")
    if hourly_rate_cents < 0:
        raise ValidationError("hourly rate must not be negative")
    with store.transaction():
        if member_id is not None:
            get_member(store, member_id)
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO staff (name, member_id, role, hourly_rate_cents,"
            " created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cleaned, member_id, role, hourly_rate_cents, actor, stamp, stamp),
        )
        staff_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="staff.added",
            entity="staff",
            entity_id=staff_id,
            detail={"name": cleaned, "role": role},
        )
        return get_staff(store, staff_id)


def set_staff_status(store: Store, staff_id: int, status: str, *, actor: str) -> StaffMember:
    from kilnkeeper.errors import ValidationError, require_actor
    from kilnkeeper.timewin import format_instant, now_utc

    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        get_staff(store, staff_id)
        store.execute(
            "UPDATE staff SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), staff_id),
        )
        store.audit(
            actor=actor,
            action=f"staff.{status}",
            entity="staff",
            entity_id=staff_id,
            detail={},
        )
        return get_staff(store, staff_id)


def update_staff_rate(
    store: Store, staff_id: int, *, hourly_rate_cents: int, actor: str
) -> StaffMember:
    """Change the going rate; existing shifts keep their snapshot."""
    from kilnkeeper.errors import ValidationError, require_actor
    from kilnkeeper.timewin import format_instant, now_utc

    actor = require_actor(actor)
    if hourly_rate_cents < 0:
        raise ValidationError("hourly rate must not be negative")
    with store.transaction():
        before = get_staff(store, staff_id)
        store.execute(
            "UPDATE staff SET hourly_rate_cents = ?, updated_at = ? WHERE id = ?",
            (hourly_rate_cents, format_instant(now_utc()), staff_id),
        )
        store.audit(
            actor=actor,
            action="staff.rate_updated",
            entity="staff",
            entity_id=staff_id,
            detail={
                "from_cents": before.hourly_rate_cents,
                "to_cents": hourly_rate_cents,
            },
        )
        return get_staff(store, staff_id)


def find_staff_by_name_role(store: Store, name: str, role: str) -> StaffMember | None:
    row = store.one(
        "SELECT * FROM staff WHERE name = ? AND role = ? ORDER BY id LIMIT 1",
        (name, role),
    )
    return None if row is None else _from_row(row)
