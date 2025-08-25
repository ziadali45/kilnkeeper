"""Staff unavailability: leave windows that block scheduling."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import ClauseBuilder, get_or_404
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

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
    store: Store, *, staff_id: int | None = None, status: str | None = None
) -> list[Unavailability]:
    builder = ClauseBuilder().choice("status", status, STATUSES).eq("staff_id", staff_id)
    rows = store.all(
        f"SELECT * FROM staff_unavailability{builder.where()} ORDER BY starts_at, id",
        builder.params,
    )
    return [_from_row(row) for row in rows]
