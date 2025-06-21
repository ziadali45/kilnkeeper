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

