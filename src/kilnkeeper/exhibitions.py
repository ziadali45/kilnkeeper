"""Exhibitions: a show reserves a room window.

Draft exhibitions hold nothing; opening one commits the room for
its window against bookings, class sessions and other open shows.
Entries, judging and exhibition sales live in sibling modules.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

STATUSES = ("draft", "open", "closed", "cancelled")


@dataclass(frozen=True)
class Exhibition:
    id: int
    name: str
    room_resource_id: int
    window: Window
    entry_fee_cents: int
    commission_percent: int
    status: str
    cancel_reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "room_resource_id": self.room_resource_id,
            "starts_at": format_instant(self.window.start),
            "ends_at": format_instant(self.window.end),
            "entry_fee_cents": self.entry_fee_cents,
            "commission_percent": self.commission_percent,
            "status": self.status,
            "cancel_reason": self.cancel_reason,
        }


def _from_row(row: sqlite3.Row) -> Exhibition:
    return Exhibition(
        id=int(row["id"]),
        name=str(row["name"]),
        room_resource_id=int(row["room_resource_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        entry_fee_cents=int(row["entry_fee_cents"]),
        commission_percent=int(row["commission_percent"]),
        status=str(row["status"]),
        cancel_reason=str(row["cancel_reason"]),
    )


def get_exhibition(store: Store, exhibition_id: int) -> Exhibition:
    return _from_row(get_or_404(store, "exhibition", exhibition_id))


def list_exhibitions(
    store: Store,
    *,
    status: str | None = None,
    room_resource_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Exhibition]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    builder.eq("room_resource_id", room_resource_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM exhibitions{builder.where()} ORDER BY starts_at, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]
