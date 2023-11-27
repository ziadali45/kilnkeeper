"""Bookings: conflict-checked reservations of studio resources.

Rules, all checked inside one write transaction so two desks cannot race:

- The member must be active and the resource in service.
- Setup/cleanup buffers widen both the new booking and existing ones;
  touching windows do not conflict, buffered overlaps do.
- Capacity is a peak-concurrency rule, not a sum: three shelf bookings of
  two units each only conflict if their windows actually coincide.
- Maintenance windows block the buffered window entirely.
- A kiln booking also cross-checks planned/firing/cooling kiln loads:
  the same kiln cannot be booked by a member and fired in one window.
- A member cannot hold two hands-on bookings (wheel, table, room) at the
  same time; shelf and kiln bookings run unattended and are exempt.
- Price is the hourly rate prorated per minute, rounded half-up to a cent.
  A wheel booking draws on the member's membership wheel minutes first
  (judged at the booking start); only the uncovered remainder is charged.
  ``price_cents`` is always that net amount, ``gross_price_cents`` the
  undiscounted price.
- Cancelling inside 24 hours of the start keeps a 50% fee; earlier is free.
- A priced booking raises a billing charge at creation; cancelling voids
  that charge and, when late, replaces it with the cancellation fee.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.allowance import consume_allowance, release_allowance
from kilnkeeper.billing import create_charge, find_source_charge, void_charge
from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.memberships import coverage
from kilnkeeper.resources import Resource, get_resource, maintenance_overlapping
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

STATUSES = ("confirmed", "cancelled", "completed", "no_show")
HANDS_ON_KINDS = ("wheel", "table", "room")
MAX_MINUTES = {
    "wheel": 4 * 60,
    "table": 8 * 60,
    "room": 12 * 60,
    "kiln": 72 * 60,
    "shelf": 90 * 24 * 60,
}
MIN_MINUTES = 15
LATE_CANCEL_WINDOW = timedelta(hours=24)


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
    )


def get_booking(store: Store, booking_id: int) -> Booking:
    row = store.one("SELECT * FROM bookings WHERE id = ?", (booking_id,))
    if row is None:
        raise NotFoundError(f"no booking with id {booking_id}", details={"booking_id": booking_id})
    return _from_row(row)


def price_for_minutes(hourly_rate_cents: int, minutes: int, quantity: int) -> int:
    """Hourly rate prorated per minute per unit, rounded half-up."""
    numerator = hourly_rate_cents * minutes * quantity
    return (numerator + 30) // 60


def price_for(resource: Resource, window: Window, quantity: int) -> int:
    return price_for_minutes(resource.hourly_rate_cents, window.minutes, quantity)


def _confirmed_overlapping(store: Store, resource: Resource, window: Window) -> list[Booking]:
    buffered = resource.buffered(window)
    reach = timedelta(minutes=resource.setup_minutes + resource.cleanup_minutes)
    rows = store.all(
        "SELECT * FROM bookings WHERE resource_id = ? AND status = 'confirmed'"
        " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
        (
            resource.id,
            format_instant(buffered.end + reach),
            format_instant(buffered.start - reach),
        ),
    )
    bookings = [_from_row(row) for row in rows]
    return [b for b in bookings if resource.buffered(b.window).overlaps(buffered)]


def peak_usage(bookings: list[Booking], resource: Resource, window: Window) -> int:
    """Maximum concurrent quantity inside ``window`` (buffers included)."""
    buffered = resource.buffered(window)
    events: list[tuple[datetime, int]] = []
    for booking in bookings:
        span = resource.buffered(booking.window).intersection(buffered)
        if span is None:
            continue
        events.append((span.start, booking.quantity))
        events.append((span.end, -booking.quantity))
    # Ends sort before starts at the same instant: half-open windows.
    events.sort(key=lambda event: (event[0], event[1]))
    peak = 0
    running = 0
    for _instant, delta in events:
        running += delta
        peak = max(peak, running)
    return peak


def _check_member_hands_on(
    store: Store, member_id: int, resource: Resource, window: Window
) -> None:
    if resource.kind not in HANDS_ON_KINDS:
        return
    rows = store.all(
        "SELECT b.*, r.kind AS kind FROM bookings b JOIN resources r ON r.id = b.resource_id"
        " WHERE b.member_id = ? AND b.status = 'confirmed'"
        " AND b.starts_at < ? AND ? < b.ends_at",
        (member_id, format_instant(window.end), format_instant(window.start)),
    )
    for row in rows:
        if str(row["kind"]) in HANDS_ON_KINDS:
            raise ConflictError(
                "member already holds a hands-on booking in that window",
                details={"booking_id": int(row["id"])},
            )


def _check_kiln_loads(store: Store, resource: Resource, window: Window) -> None:
    """A kiln under a planned/firing/cooling load cannot also be booked."""
    if resource.kind != "kiln":
        return
    buffered = resource.buffered(window)
    reach = timedelta(minutes=resource.setup_minutes + resource.cleanup_minutes)
    rows = store.all(
        "SELECT id, starts_at, ends_at FROM kiln_loads WHERE kiln_resource_id = ?"
        " AND state IN ('planned', 'firing', 'cooling')"
        " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
        (resource.id, format_instant(buffered.end + reach), format_instant(buffered.start - reach)),
    )
    for row in rows:
        load_window = Window(
            parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))
        )
        if resource.buffered(load_window).overlaps(buffered):
            raise ConflictError(
                "kiln already has a firing load in that window",
                details={"load_id": int(row["id"])},
            )


def create_booking(
    store: Store,
    *,
    member_id: int,
    resource_id: int,
    window: Window,
    actor: str,
    quantity: int = 1,
    now: datetime | None = None,
) -> Booking:
    actor = require_actor(actor)
    moment = now or now_utc()
    if window.start < moment:
        raise ValidationError("a booking cannot start in the past")
    if window.minutes < MIN_MINUTES:
        raise ValidationError(f"a booking must last at least {MIN_MINUTES} minutes")
    if quantity < 1:
        raise ValidationError("quantity must be at least 1")
    with store.transaction():
        member = get_member(store, member_id)
        if member.status != "active":
            raise ConflictError(f"member {member_id} is {member.status}, not active")
        resource = get_resource(store, resource_id)
        if not resource.is_bookable:
            raise ConflictError(f"resource {resource_id} is {resource.status}")
        if window.minutes > MAX_MINUTES[resource.kind]:
            raise ValidationError(
                f"a {resource.kind} booking may last at most {MAX_MINUTES[resource.kind]} minutes"
            )
        if quantity > resource.capacity:
            raise ConflictError(
                f"quantity {quantity} exceeds capacity {resource.capacity}",
                details={"capacity": resource.capacity},
            )
        blocked = maintenance_overlapping(store, resource_id, resource.buffered(window))
        if blocked:
            raise ConflictError(
                "resource is under maintenance in that window",
                details={"maintenance_id": blocked[0].id, "reason": blocked[0].reason},
            )
        existing = _confirmed_overlapping(store, resource, window)
        peak = peak_usage(existing, resource, window)
        if peak + quantity > resource.capacity:
            raise ConflictError(
                "resource capacity is exhausted in that window",
                details={"capacity": resource.capacity, "peak_usage": peak},
            )
        _check_kiln_loads(store, resource, window)
        _check_member_hands_on(store, member_id, resource, window)
        gross_price = price_for(resource, window, quantity)
        period = None
        covered_minutes = 0
        if resource.kind == "wheel":
            period, covered_minutes = coverage(
                store,
                member_id=member_id,
                instant=window.start,
                allowance="wheel_minutes",
                wanted=window.minutes,
            )
        price = price_for_minutes(
            resource.hourly_rate_cents, window.minutes - covered_minutes, quantity
        )
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO bookings (member_id, resource_id, starts_at, ends_at, quantity,"
            " status, price_cents, gross_price_cents, covered_minutes, membership_period_id,"
            " created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                resource_id,
                format_instant(window.start),
                format_instant(window.end),
                quantity,
                price,
                gross_price,
                covered_minutes,
                period.id if period is not None and covered_minutes > 0 else None,
                actor,
                stamp,
                stamp,
            ),
        )
        booking_id = int(cursor.lastrowid or 0)
        if period is not None and covered_minutes > 0:
            consume_allowance(
                store,
                period_id=period.id,
                allowance="wheel_minutes",
                amount=covered_minutes,
                source_type="booking",
                source_id=booking_id,
                actor=actor,
            )
        store.audit(
            actor=actor,
            action="booking.created",
            entity="booking",
            entity_id=booking_id,
            detail={
                "member_id": member_id,
                "resource_id": resource_id,
                "price_cents": price,
                "gross_price_cents": gross_price,
                "covered_minutes": covered_minutes,
                "membership_period_id": period.id if period is not None else None,
            },
        )
        if price > 0:
            create_charge(
                store,
                member_id=member_id,
                kind="booking",
                amount_cents=price,
                description=f"{resource.kind} booking: {resource.name}",
                actor=actor,
                source_type="booking",
                source_id=booking_id,
            )
        return get_booking(store, booking_id)


def cancel_booking(
    store: Store, booking_id: int, *, actor: str, now: datetime | None = None
) -> Booking:
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        booking = get_booking(store, booking_id)
        if booking.status != "confirmed":
            raise ConflictError(f"booking {booking_id} is {booking.status}, cannot cancel")
        late = booking.window.start - moment < LATE_CANCEL_WINDOW
        # The fee is 50% of the net price; a fully covered late cancel
        # costs the allowance but no money. An early cancel hands the
        # covered minutes back to the period.
        fee = (booking.price_cents + 1) // 2 if late else 0
        released = 0
        if not late and booking.covered_minutes > 0:
            event = release_allowance(
                store,
                allowance="wheel_minutes",
                source_type="booking",
                source_id=booking_id,
                actor=actor,
            )
            released = event.amount if event is not None else 0
        store.execute(
            "UPDATE bookings SET status = 'cancelled', cancellation_fee_cents = ?,"
            " cancelled_at = ?, updated_at = ? WHERE id = ?",
            (fee, format_instant(moment), format_instant(moment), booking_id),
        )
        store.audit(
            actor=actor,
            action="booking.cancelled",
            entity="booking",
            entity_id=booking_id,
            detail={"fee_cents": fee, "late": late, "released_minutes": released},
        )
        original = find_source_charge(
            store, source_type="booking", source_id=booking_id, kind="booking"
        )
        if original is not None and not original.is_voided:
            void_charge(store, original.id, actor=actor, reason="booking cancelled")
        if fee > 0:
            create_charge(
                store,
                member_id=booking.member_id,
                kind="cancellation",
                amount_cents=fee,
                description=f"late cancellation fee for booking {booking_id}",
                actor=actor,
                source_type="booking",
                source_id=booking_id,
            )
        return get_booking(store, booking_id)


def complete_booking(
    store: Store, booking_id: int, *, actor: str, no_show: bool = False
) -> Booking:
    actor = require_actor(actor)
    with store.transaction():
        booking = get_booking(store, booking_id)
        if booking.status != "confirmed":
            raise ConflictError(f"booking {booking_id} is {booking.status}")
        status = "no_show" if no_show else "completed"
        store.execute(
            "UPDATE bookings SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), booking_id),
        )
        # A no-show forfeits covered minutes exactly like a late cancel:
        # the included time was held for the member.
        store.audit(
            actor=actor,
            action=f"booking.{status}",
            entity="booking",
            entity_id=booking_id,
            detail={
                "covered_minutes": booking.covered_minutes,
                "allowance_forfeited": bool(no_show and booking.covered_minutes > 0),
            },
        )
        return get_booking(store, booking_id)


def list_bookings(
    store: Store,
    *,
    member_id: int | None = None,
    resource_id: int | None = None,
    status: str | None = None,
    overlapping: Window | None = None,
) -> list[Booking]:
    clauses: list[str] = []
    params: list[object] = []
    if member_id is not None:
        clauses.append("member_id = ?")
        params.append(member_id)
    if resource_id is not None:
        clauses.append("resource_id = ?")
        params.append(resource_id)
    if status is not None:
        if status not in STATUSES:
            raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
        clauses.append("status = ?")
        params.append(status)
    if overlapping is not None:
        clauses.append("starts_at < ? AND ? < ends_at")
        params.extend([format_instant(overlapping.end), format_instant(overlapping.start)])
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(f"SELECT * FROM bookings{where} ORDER BY starts_at, id", params)
    return [_from_row(row) for row in rows]
