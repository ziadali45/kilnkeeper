"""Series exceptions and cancellation: skip, move, cancel, show.

One exception per occurrence date, ever. Skipping cancels the
occurrence under the normal fee policy unless the studio waives the
fee (audited); moving is fee-free and atomic — if the replacement
cannot be created, nothing changes. Cancelling a series touches only
future confirmed occurrences and leaves history and charges intact.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import find_source_charge, void_charge
from kilnkeeper.bookings import Booking, cancel_booking, create_booking
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.series import BookingSeries, get_series, series_bookings
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc
from kilnkeeper.waitlist import expire_waitlist, promote_waitlist


@dataclass(frozen=True)
class SeriesException:
    id: int
    series_id: int
    occurrence_date: str
    kind: str
    new_starts_at: str | None
    new_ends_at: str | None
    booking_id: int | None
    created_by: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "series_id": self.series_id,
            "occurrence_date": self.occurrence_date,
            "kind": self.kind,
            "new_starts_at": self.new_starts_at,
            "new_ends_at": self.new_ends_at,
            "booking_id": self.booking_id,
            "created_by": self.created_by,
        }


def _exception_from_row(row: sqlite3.Row) -> SeriesException:
    return SeriesException(
        id=int(row["id"]),
        series_id=int(row["series_id"]),
        occurrence_date=str(row["occurrence_date"]),
        kind=str(row["kind"]),
        new_starts_at=row["new_starts_at"],
        new_ends_at=row["new_ends_at"],
        booking_id=row["booking_id"],
        created_by=str(row["created_by"]),
    )


def list_exceptions(store: Store, series_id: int) -> list[SeriesException]:
    get_series(store, series_id)
    rows = store.all(
        "SELECT * FROM booking_series_exceptions WHERE series_id = ? ORDER BY occurrence_date, id",
        (series_id,),
    )
    return [_exception_from_row(row) for row in rows]


def derived_status(store: Store, series: BookingSeries, *, now: datetime | None = None) -> str:
    """Stored status, with active series completing once nothing is future."""
    if series.status != "active":
        return series.status
    moment = now or now_utc()
    future = [
        booking
        for booking in series_bookings(store, series.id)
        if booking.status == "confirmed" and booking.window.end > moment
    ]
    return "active" if future else "completed"


def show_series(store: Store, series_id: int, *, now: datetime | None = None) -> dict[str, object]:
    series = get_series(store, series_id)
    payload = series.to_dict()
    payload["status"] = derived_status(store, series, now=now)
    payload["bookings"] = [booking.to_dict() for booking in series_bookings(store, series_id)]
    payload["exceptions"] = [item.to_dict() for item in list_exceptions(store, series_id)]
    return payload


def _occurrence(store: Store, series_id: int, occurrence_date: str) -> Booking:
    for booking in series_bookings(store, series_id):
        if booking.occurrence_date == occurrence_date:
            return booking
    raise ValidationError(
        f"{occurrence_date} is not an occurrence date of series {series_id}",
        details={"series_id": series_id, "occurrence_date": occurrence_date},
    )


def _check_no_exception(store: Store, series_id: int, occurrence_date: str) -> None:
    row = store.one(
        "SELECT id FROM booking_series_exceptions WHERE series_id = ? AND occurrence_date = ?",
        (series_id, occurrence_date),
    )
    if row is not None:
        raise ConflictError(
            "that occurrence already has an exception",
            details={"exception_id": int(row["id"]), "occurrence_date": occurrence_date},
        )


def _record_exception(
    store: Store,
    *,
    series_id: int,
    occurrence_date: str,
    kind: str,
    actor: str,
    moment: datetime,
    booking_id: int | None,
    new_window: Window | None = None,
) -> SeriesException:
    cursor = store.execute(
        "INSERT INTO booking_series_exceptions"
        " (series_id, occurrence_date, kind, new_starts_at, new_ends_at,"
        " booking_id, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            series_id,
            occurrence_date,
            kind,
            format_instant(new_window.start) if new_window else None,
            format_instant(new_window.end) if new_window else None,
            booking_id,
            actor,
            format_instant(moment),
        ),
    )
    exception_id = int(cursor.lastrowid or 0)
    store.audit(
        actor=actor,
        action=f"series.exception_{kind}",
        entity="booking_series",
        entity_id=series_id,
        detail={"occurrence_date": occurrence_date, "booking_id": booking_id},
    )
    row = store.one("SELECT * FROM booking_series_exceptions WHERE id = ?", (exception_id,))
    assert row is not None
    return _exception_from_row(row)


def _waive_cancellation_fee(store: Store, booking: Booking, *, actor: str) -> None:
    if booking.cancellation_fee_cents <= 0:
        return
    charge = find_source_charge(
        store, source_type="booking", source_id=booking.id, kind="cancellation"
    )
    if charge is not None and not charge.is_voided:
        void_charge(store, charge.id, actor=actor, reason="series fee waived by studio")


def skip_occurrence(
    store: Store,
    series_id: int,
    occurrence_date: str,
    *,
    actor: str,
    waive_fee: bool = False,
    now: datetime | None = None,
) -> SeriesException:
    """Skip one occurrence: cancel it (fee policy, optionally waived)."""
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        get_series(store, series_id)
        _check_no_exception(store, series_id, occurrence_date)
        booking = _occurrence(store, series_id, occurrence_date)
        if booking.status == "confirmed":
            cancelled = cancel_booking(
                store,
                booking.id,
                actor=actor,
                now=moment,
                record_series_exception=False,
            )
            if waive_fee:
                _waive_cancellation_fee(store, cancelled, actor=actor)
        return _record_exception(
            store,
            series_id=series_id,
            occurrence_date=occurrence_date,
            kind="skip",
            actor=actor,
            moment=moment,
            booking_id=booking.id,
        )


def move_occurrence(
    store: Store,
    series_id: int,
    occurrence_date: str,
    *,
    new_window: Window,
    actor: str,
    now: datetime | None = None,
) -> SeriesException:
    """Move one occurrence fee-free; replacement failure changes nothing.

    A move keeps the series duration: a longer or shorter window is a
    new booking at a new price, not a fee-free rearrangement.
    """
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        series = get_series(store, series_id)
        if new_window.minutes != series.duration_minutes:
            raise ValidationError(
                "a moved occurrence keeps the series duration"
                f" ({series.duration_minutes} minutes), got {new_window.minutes}",
                details={
                    "duration_minutes": series.duration_minutes,
                    "requested_minutes": new_window.minutes,
                },
            )
        _check_no_exception(store, series_id, occurrence_date)
        booking = _occurrence(store, series_id, occurrence_date)
        if booking.status != "confirmed" or booking.window.start <= moment:
            raise StateTransitionError(
                "only a future confirmed occurrence can be moved",
                details={"booking_id": booking.id, "status": booking.status},
            )
        cancelled = cancel_booking(
            store,
            booking.id,
            actor=actor,
            now=moment,
            record_series_exception=False,
            offer_to_waitlist=False,
        )
        _waive_cancellation_fee(store, cancelled, actor=actor)
        replacement = create_booking(
            store,
            member_id=series.member_id,
            resource_id=series.resource_id,
            window=new_window,
            quantity=series.quantity,
            actor=actor,
            now=moment,
        )
        # Only now offer whatever capacity the move actually freed; a
        # disjoint move still releases the old window to the waitlist.
        expire_waitlist(store, actor=actor, now=moment, resource_id=series.resource_id)
        promote_waitlist(store, series.resource_id, actor=actor, now=moment)
        return _record_exception(
            store,
            series_id=series_id,
            occurrence_date=occurrence_date,
            kind="move",
            actor=actor,
            moment=moment,
            booking_id=replacement.id,
            new_window=new_window,
        )


def cancel_series(
    store: Store,
    series_id: int,
    *,
    actor: str,
    waive_fees: bool = False,
    now: datetime | None = None,
) -> BookingSeries:
    """Cancel future confirmed occurrences; history stays untouched."""
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        series = get_series(store, series_id)
        if series.status == "cancelled":
            raise ConflictError(f"series {series_id} is already cancelled")
        cancelled_ids: list[int] = []
        for booking in series_bookings(store, series_id):
            if booking.status == "confirmed" and booking.window.start > moment:
                cancelled = cancel_booking(
                    store,
                    booking.id,
                    actor=actor,
                    now=moment,
                    record_series_exception=False,
                )
                if waive_fees:
                    _waive_cancellation_fee(store, cancelled, actor=actor)
                cancelled_ids.append(booking.id)
        store.execute(
            "UPDATE booking_series SET status = 'cancelled', updated_at = ? WHERE id = ?",
            (format_instant(moment), series_id),
        )
        store.audit(
            actor=actor,
            action="series.cancelled",
            entity="booking_series",
            entity_id=series_id,
            detail={"cancelled_booking_ids": cancelled_ids, "waive_fees": waive_fees},
        )
        return get_series(store, series_id)
