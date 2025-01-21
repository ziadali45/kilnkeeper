"""Recurring booking series: materialised occurrences, narrow weekly rule.

Every occurrence is a real booking row created through the normal
booking rules, so capacity, waitlist holds, charges and cancellation
fees all work per occurrence. Creation is all-or-nothing by default;
partial creation reports every skipped date and records a skip
exception explaining the gap — occurrences are never silently dropped.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.bookings import Booking, booking_from_row, create_booking
from kilnkeeper.errors import ConflictError, KilnkeeperError, require_actor
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.recurrence import expand_series
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc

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
    """Occurrences plus move replacements linked from exceptions."""
    rows = store.all(
        "SELECT bookings.* FROM bookings"
        " LEFT JOIN booking_series_exceptions AS moved"
        " ON moved.kind = 'move' AND moved.booking_id = bookings.id"
        " AND moved.series_id = ?"
        " WHERE bookings.series_id = ? OR moved.id IS NOT NULL"
        " ORDER BY bookings.starts_at, bookings.id",
        (series_id, series_id),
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


def _existing_by_request(store: Store, request_id: str) -> BookingSeries | None:
    row = store.one("SELECT * FROM booking_series WHERE request_id = ?", (request_id,))
    return _from_row(row) if row is not None else None


def create_series(
    store: Store,
    *,
    member_id: int,
    resource_id: int,
    first_window: Window,
    timezone_name: str,
    count: int,
    actor: str,
    interval_weeks: int = 1,
    quantity: int = 1,
    request_id: str | None = None,
    allow_partial: bool = False,
    now: datetime | None = None,
) -> SeriesResult:
    """Create a series and materialise every occurrence as a booking."""
    actor = require_actor(actor)
    moment = now or now_utc()
    duration = first_window.minutes
    occurrences = expand_series(
        first_window.start,
        timezone_name=timezone_name,
        interval_weeks=interval_weeks,
        count=count,
        duration_minutes=duration,
    )
    with store.transaction():
        if request_id is not None:
            existing = _existing_by_request(store, request_id)
            if existing is not None:
                same = (
                    existing.member_id == member_id
                    and existing.resource_id == resource_id
                    and existing.quantity == quantity
                    and existing.timezone == timezone_name
                    and existing.first_starts_at == format_instant(first_window.start)
                    and existing.duration_minutes == duration
                    and existing.interval_weeks == interval_weeks
                    and existing.occurrence_count == count
                )
                if not same:
                    raise ConflictError(
                        "request_id already used with different series parameters",
                        details={"series_id": existing.id},
                    )
                if existing.status == "cancelled":
                    raise ConflictError(
                        "request_id belongs to a cancelled series",
                        details={"series_id": existing.id, "status": existing.status},
                    )
                audit = store.one(
                    "SELECT detail FROM audit_log WHERE action = 'series.created'"
                    " AND entity_id = ? ORDER BY id LIMIT 1",
                    (existing.id,),
                )
                replay_skipped: list[dict[str, object]] = []
                if audit is not None:
                    replay_skipped = list(json.loads(str(audit["detail"])).get("skipped", []))
                if replay_skipped and not allow_partial:
                    raise ConflictError(
                        "request_id was created with allow_partial; replay must match",
                        details={"series_id": existing.id, "skipped": replay_skipped},
                    )
                return SeriesResult(existing, series_bookings(store, existing.id), replay_skipped)
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO booking_series (member_id, resource_id, quantity, timezone,"
            " first_starts_at, duration_minutes, interval_weeks, occurrence_count,"
            " status, request_id, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                member_id,
                resource_id,
                quantity,
                timezone_name,
                format_instant(first_window.start),
                duration,
                interval_weeks,
                count,
                request_id,
                actor,
                stamp,
                stamp,
            ),
        )
        series_id = int(cursor.lastrowid or 0)
        bookings: list[Booking] = []
        skipped: list[dict[str, object]] = []
        for occurrence in occurrences:
            try:
                with store.savepoint("series_occurrence"):
                    bookings.append(
                        create_booking(
                            store,
                            member_id=member_id,
                            resource_id=resource_id,
                            window=occurrence.window,
                            quantity=quantity,
                            actor=actor,
                            now=moment,
                            series_id=series_id,
                            occurrence_date=occurrence.local_date,
                        )
                    )
            except KilnkeeperError as error:
                if not allow_partial:
                    error.details.setdefault("occurrence_date", occurrence.local_date)
                    raise
                skipped.append(
                    {
                        "occurrence_date": occurrence.local_date,
                        "code": error.code,
                        "message": error.message,
                    }
                )
                store.execute(
                    "INSERT INTO booking_series_exceptions"
                    " (series_id, occurrence_date, kind, created_by, created_at)"
                    " VALUES (?, ?, 'skip', ?, ?)",
                    (series_id, occurrence.local_date, actor, stamp),
                )
        if allow_partial and not bookings:
            # Zero successes is a failure, not a partial success: roll
            # back the series row and its skip exceptions entirely.
            raise ConflictError(
                "no occurrence could be booked; series not created",
                details={"skipped": skipped},
            )
        store.audit(
            actor=actor,
            action="series.created",
            entity="booking_series",
            entity_id=series_id,
            detail={
                "member_id": member_id,
                "resource_id": resource_id,
                "occurrence_count": count,
                "created": len(bookings),
                "skipped": skipped,
            },
        )
        return SeriesResult(get_series(store, series_id), bookings, skipped)
