"""Staff unavailability: leave windows that block scheduling."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, require_actor
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.staff import get_staff
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

STATUSES = ("active", "cancelled")


@dataclass(frozen=True)
class Unavailability:
    id: int
    staff_id: int
    window: Window
    reason: str
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "staff_id": self.staff_id,
            "starts_at": format_instant(self.window.start),
            "ends_at": format_instant(self.window.end),
            "reason": self.reason,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> Unavailability:
    return Unavailability(
        id=int(row["id"]),
        staff_id=int(row["staff_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        reason=str(row["reason"]),
        status=str(row["status"]),
    )


def get_unavailability(store: Store, unavailability_id: int) -> Unavailability:
    return _from_row(get_or_404(store, "staff unavailability", unavailability_id))


def list_unavailability(
    store: Store,
    *,
    staff_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Unavailability]:
    builder = ClauseBuilder().choice("status", status, STATUSES).eq("staff_id", staff_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM staff_unavailability{builder.where()} ORDER BY starts_at, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def add_unavailability(
    store: Store, *, staff_id: int, window: Window, actor: str, reason: str = ""
) -> Unavailability:
    actor = require_actor(actor)
    with store.transaction():
        person = get_staff(store, staff_id)
        if person.status != "active":
            raise ConflictError(f"staff {staff_id} is {person.status}")
        duplicate = store.one(
            "SELECT id FROM staff_unavailability WHERE staff_id = ?"
            " AND status = 'active' AND starts_at <= ? AND ? <= ends_at"
            " ORDER BY id LIMIT 1",
            (staff_id, format_instant(window.start), format_instant(window.end)),
        )
        if duplicate is not None:
            raise ConflictError(
                f"staff {staff_id} already unavailable then (record {int(duplicate['id'])})",
                details={"staff_id": staff_id, "unavailability_id": int(duplicate["id"])},
            )
        clash = store.one(
            "SELECT id FROM staff_shifts WHERE staff_id = ?"
            " AND status IN ('scheduled', 'completed')"
            " AND starts_at < ? AND ? < ends_at ORDER BY id LIMIT 1",
            (staff_id, format_instant(window.end), format_instant(window.start)),
        )
        if clash is not None:
            raise ConflictError(
                f"staff {staff_id} has shift {int(clash['id'])} in that window; "
                "swap or cancel it first",
                details={"staff_id": staff_id, "shift_id": int(clash["id"])},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO staff_unavailability (staff_id, starts_at, ends_at, reason,"
            " created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                staff_id,
                format_instant(window.start),
                format_instant(window.end),
                reason.strip(),
                actor,
                stamp,
                stamp,
            ),
        )
        unavailability_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="staff_unavailability.added",
            entity="staff_unavailability",
            entity_id=unavailability_id,
            detail={"staff_id": staff_id},
        )
        return get_unavailability(store, unavailability_id)


def cancel_unavailability(store: Store, unavailability_id: int, *, actor: str) -> Unavailability:
    actor = require_actor(actor)
    with store.transaction():
        record = get_unavailability(store, unavailability_id)
        if record.status != "active":
            raise ConflictError(f"unavailability {unavailability_id} already cancelled")
        store.execute(
            "UPDATE staff_unavailability SET status = 'cancelled', updated_at = ? WHERE id = ?",
            (format_instant(now_utc()), unavailability_id),
        )
        store.audit(
            actor=actor,
            action="staff_unavailability.cancelled",
            entity="staff_unavailability",
            entity_id=unavailability_id,
            detail={"staff_id": record.staff_id},
        )
        return get_unavailability(store, unavailability_id)


def check_available(store: Store, staff_id: int, window: Window) -> None:
    """Refuse scheduling over an active unavailability window."""
    clash = store.one(
        "SELECT id FROM staff_unavailability WHERE staff_id = ? AND status = 'active'"
        " AND starts_at < ? AND ? < ends_at ORDER BY id LIMIT 1",
        (staff_id, format_instant(window.end), format_instant(window.start)),
    )
    if clash is not None:
        raise ConflictError(
            f"staff {staff_id} is unavailable in that window",
            details={"staff_id": staff_id, "unavailability_id": int(clash["id"])},
        )
