"""Booking record and read queries.

Split from :mod:`kilnkeeper.bookings` (the write rules) so the model
and its queries can be imported without the pricing/promo stack.
``bookings`` re-exports these names; existing imports keep working.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

STATUSES = ("confirmed", "cancelled", "completed", "no_show")


@dataclass(frozen=True)
class Booking:
    id: int
    member_id: int
    resource_id: int
    window: Window
    quantity: int
    status: str
    price_cents: int
    gross_price_cents: int
    covered_minutes: int
    membership_period_id: int | None
    cancellation_fee_cents: int
    cancelled_at: str | None
    created_by: str
    series_id: int | None = None
    occurrence_date: str | None = None
    promo_discount_cents: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "resource_id": self.resource_id,
            "window": self.window.to_dict(),
            "quantity": self.quantity,
            "status": self.status,
            "price_cents": self.price_cents,
            "gross_price_cents": self.gross_price_cents,
            "covered_minutes": self.covered_minutes,
            "membership_period_id": self.membership_period_id,
            "cancellation_fee_cents": self.cancellation_fee_cents,
            "cancelled_at": self.cancelled_at,
            "created_by": self.created_by,
            "series_id": self.series_id,
            "occurrence_date": self.occurrence_date,
            "promo_discount_cents": self.promo_discount_cents,
        }


def _from_row(row: sqlite3.Row) -> Booking:
    return Booking(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        resource_id=int(row["resource_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        quantity=int(row["quantity"]),
        status=str(row["status"]),
        price_cents=int(row["price_cents"]),
        gross_price_cents=int(row["gross_price_cents"]),
        covered_minutes=int(row["covered_minutes"]),
        membership_period_id=row["membership_period_id"],
        cancellation_fee_cents=int(row["cancellation_fee_cents"]),
        cancelled_at=row["cancelled_at"],
        created_by=str(row["created_by"]),
        series_id=row["series_id"],
        occurrence_date=row["occurrence_date"],
        promo_discount_cents=int(row["promo_discount_cents"]),
    )


def get_booking(store: Store, booking_id: int) -> Booking:
    return _from_row(get_or_404(store, "booking", booking_id))


def booking_from_row(row: sqlite3.Row) -> Booking:
    """Map a bookings row; shared by series occurrence listing."""
    return _from_row(row)


def list_bookings(
    store: Store,
    *,
    member_id: int | None = None,
    resource_id: int | None = None,
    status: str | None = None,
    overlapping: Window | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Booking]:
    builder = ClauseBuilder().eq("member_id", member_id).eq("resource_id", resource_id)
    builder.choice("status", status, STATUSES)
    if overlapping is not None:
        builder.raw(
            "starts_at < ? AND ? < ends_at",
            format_instant(overlapping.end),
            format_instant(overlapping.start),
        )
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM bookings{builder.where()} ORDER BY starts_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
