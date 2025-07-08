"""Staff shifts: who is on, in what role, and whether they showed.

A shift snapshots the staff member's hourly rate at scheduling time,
so a later rate change never rewrites pay already earned. One
person cannot hold two overlapping live shifts.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

STATUSES = ("scheduled", "completed", "cancelled", "no_show")


@dataclass(frozen=True)
class Shift:
    id: int
    staff_id: int
    role: str
    window: Window
    status: str
    hourly_rate_cents: int
    notes: str

    @property
    def minutes(self) -> int:
        return self.window.minutes

    @property
    def pay_cents(self) -> int:
        """Minutes at the snapshotted rate, rounded half-up."""
        return (self.hourly_rate_cents * self.minutes + 30) // 60

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "staff_id": self.staff_id,
            "role": self.role,
            "starts_at": format_instant(self.window.start),
            "ends_at": format_instant(self.window.end),
            "status": self.status,
            "hourly_rate_cents": self.hourly_rate_cents,
            "minutes": self.minutes,
            "pay_cents": self.pay_cents if self.status == "completed" else None,
            "notes": self.notes,
        }


def _from_row(row: sqlite3.Row) -> Shift:
    return Shift(
        id=int(row["id"]),
        staff_id=int(row["staff_id"]),
        role=str(row["role"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        status=str(row["status"]),
        hourly_rate_cents=int(row["hourly_rate_cents"]),
        notes=str(row["notes"]),
    )


def get_shift(store: Store, shift_id: int) -> Shift:
    return _from_row(get_or_404(store, "staff shift", shift_id))


def list_shifts(
    store: Store,
    *,
    staff_id: int | None = None,
    status: str | None = None,
    role: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Shift]:
    from kilnkeeper.query import ClauseBuilder, page_clause
    from kilnkeeper.staff import ROLES

    builder = ClauseBuilder().choice("status", status, STATUSES)
    builder.choice("role", role, ROLES).eq("staff_id", staff_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM staff_shifts{builder.where()} ORDER BY starts_at, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def schedule_shift(
    store: Store,
    *,
    staff_id: int,
    window: Window,
    actor: str,
    role: str | None = None,
    notes: str = "",
) -> Shift:
    from kilnkeeper.errors import ConflictError, ValidationError, require_actor
    from kilnkeeper.staff import ROLES, get_staff
    from kilnkeeper.timewin import now_utc

    actor = require_actor(actor)
    with store.transaction():
        member = get_staff(store, staff_id)
        if member.status != "active":
            raise ConflictError(f"staff {staff_id} is {member.status} and cannot be scheduled")
        shift_role = role or member.role
        if shift_role not in ROLES:
            raise ValidationError(f"role must be one of {ROLES}, got {shift_role!r}")
        clash = store.one(
            "SELECT id FROM staff_shifts WHERE staff_id = ?"
            " AND status IN ('scheduled', 'completed')"
            " AND starts_at < ? AND ? < ends_at ORDER BY id LIMIT 1",
            (staff_id, format_instant(window.end), format_instant(window.start)),
        )
        if clash is not None:
            raise ConflictError(
                f"staff {staff_id} already has shift {int(clash['id'])} in that window",
                details={"staff_id": staff_id, "shift_id": int(clash["id"])},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO staff_shifts (staff_id, role, starts_at, ends_at,"
            " hourly_rate_cents, notes, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                staff_id,
                shift_role,
                format_instant(window.start),
                format_instant(window.end),
                member.hourly_rate_cents,
                notes.strip(),
                actor,
                stamp,
                stamp,
            ),
        )
        shift_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="staff_shift.scheduled",
            entity="staff_shift",
            entity_id=shift_id,
            detail={"staff_id": staff_id, "role": shift_role},
        )
        return get_shift(store, shift_id)


def _set_shift_status(store: Store, shift_id: int, *, actor: str, status: str) -> Shift:
    from kilnkeeper.errors import StateTransitionError, require_actor
    from kilnkeeper.timewin import now_utc

    actor = require_actor(actor)
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift.status != "scheduled":
            raise StateTransitionError(
                f"a {shift.status} shift cannot become {status}",
                details={"shift_id": shift_id, "from": shift.status},
            )
        store.execute(
            "UPDATE staff_shifts SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), shift_id),
        )
        store.audit(
            actor=actor,
            action=f"staff_shift.{status}",
            entity="staff_shift",
            entity_id=shift_id,
            detail={"staff_id": shift.staff_id},
        )
        return get_shift(store, shift_id)


def complete_shift(store: Store, shift_id: int, *, actor: str) -> Shift:
    return _set_shift_status(store, shift_id, actor=actor, status="completed")


def cancel_shift(store: Store, shift_id: int, *, actor: str) -> Shift:
    return _set_shift_status(store, shift_id, actor=actor, status="cancelled")


def no_show_shift(store: Store, shift_id: int, *, actor: str) -> Shift:
    return _set_shift_status(store, shift_id, actor=actor, status="no_show")
