"""Staff shifts: who is on, in what role, and whether they showed.

A shift snapshots the staff member's hourly rate at scheduling time,
so a later rate change never rewrites pay already earned. One
person cannot hold two overlapping live shifts.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.staff import ROLES, get_staff
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant
from kilnkeeper.unavailability import check_available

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

    actor = require_actor(actor)
    if (window.end - window.start).total_seconds() < 60:
        raise ValidationError("a shift must be at least one minute long")
    if (window.end - window.start).total_seconds() > 48 * 3600:
        raise ValidationError("a shift must be at most 48 hours long")
    with store.transaction():
        member = get_staff(store, staff_id)
        if member.status != "active":
            raise ConflictError(f"staff {staff_id} is {member.status} and cannot be scheduled")
        shift_role = role or member.role
        if shift_role != member.role and member.role != "manager":
            raise ConflictError(
                f"staff {staff_id} is {member.role}; a {shift_role} shift needs that qualification"
            )
        if shift_role not in ROLES:
            raise ValidationError(f"role must be one of {ROLES}, got {shift_role!r}")

        check_available(store, staff_id, window)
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


def _set_shift_status(
    store: Store, shift_id: int, *, actor: str, status: str, now: datetime | None = None
) -> Shift:
    actor = require_actor(actor)
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift.status != "scheduled":
            raise StateTransitionError(
                f"a {shift.status} shift cannot become {status}",
                details={"shift_id": shift_id, "from": shift.status},
            )
        # Earned pay and no-shows are facts about the past: a shift
        # that has not started yet can only be cancelled, never
        # completed (and paid) or marked no-show in advance.
        moment = now or now_utc()
        if status in ("completed", "no_show") and shift.window.start > moment:
            raise ConflictError(
                f"shift {shift_id} has not started yet; it cannot become {status}",
                details={"shift_id": shift_id, "starts_at": format_instant(shift.window.start)},
            )
        if status == "completed" and shift.window.end > moment:
            raise ConflictError(
                f"shift {shift_id} has not ended yet; it cannot become completed",
                details={"shift_id": shift_id, "ends_at": format_instant(shift.window.end)},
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


def complete_shift(
    store: Store, shift_id: int, *, actor: str, now: datetime | None = None
) -> Shift:
    return _set_shift_status(store, shift_id, actor=actor, status="completed", now=now)


def cancel_shift(store: Store, shift_id: int, *, actor: str) -> Shift:
    return _set_shift_status(store, shift_id, actor=actor, status="cancelled")


def no_show_shift(store: Store, shift_id: int, *, actor: str, now: datetime | None = None) -> Shift:
    return _set_shift_status(store, shift_id, actor=actor, status="no_show", now=now)


def swap_shift(
    store: Store,
    shift_id: int,
    *,
    to_staff_id: int,
    actor: str,
    now: datetime | None = None,
) -> Shift:
    """Hand a scheduled shift to another active staff member.

    The rate re-snapshots to the new person's rate; overlap rules
    apply to the receiver exactly as at scheduling. The receiver
    must hold the shift's role (a manager may cover any role), so a
    technician shift handed to desk staff never counts as kiln
    coverage the receiver cannot actually provide.
    """

    actor = require_actor(actor)
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift.status != "scheduled":
            raise ConflictError(f"a {shift.status} shift cannot be swapped")
        if shift.window.end <= (now or now_utc()):
            raise ConflictError(f"shift {shift_id} has ended and cannot be swapped")
        receiver = get_staff(store, to_staff_id)
        if receiver.status != "active":
            raise ConflictError(f"staff {to_staff_id} is {receiver.status}")
        if to_staff_id == shift.staff_id:
            raise ConflictError("shift already belongs to that staff member")
        if receiver.role != shift.role and receiver.role != "manager":
            raise ConflictError(
                f"staff {to_staff_id} is {receiver.role}; this is a {shift.role} shift",
                details={"staff_id": to_staff_id, "shift_role": shift.role},
            )

        check_available(store, to_staff_id, shift.window)
        clash = store.one(
            "SELECT id FROM staff_shifts WHERE staff_id = ?"
            " AND status IN ('scheduled', 'completed')"
            " AND starts_at < ? AND ? < ends_at AND id != ? ORDER BY id LIMIT 1",
            (
                to_staff_id,
                format_instant(shift.window.end),
                format_instant(shift.window.start),
                shift_id,
            ),
        )
        if clash is not None:
            raise ConflictError(
                f"staff {to_staff_id} already has shift {int(clash['id'])} in that window",
                details={"staff_id": to_staff_id, "shift_id": int(clash["id"])},
            )
        store.execute(
            "UPDATE staff_shifts SET staff_id = ?, hourly_rate_cents = ?,"
            " updated_at = ? WHERE id = ?",
            (to_staff_id, receiver.hourly_rate_cents, format_instant(now_utc()), shift_id),
        )
        store.audit(
            actor=actor,
            action="staff_shift.swapped",
            entity="staff_shift",
            entity_id=shift_id,
            detail={"from_staff_id": shift.staff_id, "to_staff_id": to_staff_id},
        )
        return get_shift(store, shift_id)
