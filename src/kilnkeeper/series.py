"""Recurring booking series: materialised occurrences, narrow weekly rule.

Every occurrence is a real booking row created through the normal
booking rules, so capacity, waitlist holds, charges and cancellation
fees all work per occurrence. Creation is all-or-nothing by default;
partial creation reports every skipped date and records a skip
exception explaining the gap — occurrences are never silently dropped.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.bookings import Booking, booking_from_row
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

STATUSES = ("active", "cancelled", "completed")


@dataclass(frozen=True)
class BookingSeries:
    id: int
    member_id: int
    resource_id: int
    quantity: int
    timezone: str
    first_starts_at: str
    duration_minutes: int
    interval_weeks: int
    occurrence_count: int
    status: str
    request_id: str | None
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "resource_id": self.resource_id,
            "quantity": self.quantity,
            "timezone": self.timezone,
            "first_starts_at": self.first_starts_at,
            "duration_minutes": self.duration_minutes,
            "interval_weeks": self.interval_weeks,
            "occurrence_count": self.occurrence_count,
            "status": self.status,
            "request_id": self.request_id,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class SeriesResult:
    series: BookingSeries
    bookings: list[Booking]
    skipped: list[dict[str, object]]

    def to_dict(self) -> dict[str, object]:
        payload = self.series.to_dict()
        payload["bookings"] = [booking.to_dict() for booking in self.bookings]
        payload["skipped"] = self.skipped
        if self.skipped:
            payload["_exit_status"] = 1
        return payload


def _from_row(row: sqlite3.Row) -> BookingSeries:
    return BookingSeries(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        resource_id=int(row["resource_id"]),
        quantity=int(row["quantity"]),
        timezone=str(row["timezone"]),
        first_starts_at=str(row["first_starts_at"]),
        duration_minutes=int(row["duration_minutes"]),
        interval_weeks=int(row["interval_weeks"]),
        occurrence_count=int(row["occurrence_count"]),
        status=str(row["status"]),
        request_id=row["request_id"],
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
    )


def get_series(store: Store, series_id: int) -> BookingSeries:
    return _from_row(get_or_404(store, "booking series", series_id))


def series_bookings(store: Store, series_id: int) -> list[Booking]:
    rows = store.all(
        "SELECT * FROM bookings WHERE series_id = ? ORDER BY starts_at, id", (series_id,)
    )
    return [booking_from_row(row) for row in rows]


def list_series(
    store: Store,
    *,
    member_id: int | None = None,
    resource_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[BookingSeries]:
    builder = ClauseBuilder().eq("member_id", member_id).eq("resource_id", resource_id)
    builder.choice("status", status, STATUSES)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM booking_series{builder.where()} ORDER BY created_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
