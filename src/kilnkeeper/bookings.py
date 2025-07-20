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

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.allowance import consume_allowance, release_allowance
from kilnkeeper.billing import create_charge, find_source_charge, void_charge
from kilnkeeper.booking_rules import (
    capacity_peak,
    check_kiln_loads,
    maintenance_blockers,
    price_for,
    price_for_minutes,
    validate_booking_request,
)
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.gift_cards import get_card_by_code
from kilnkeeper.gift_redemption import redeem_to_member, reverse_redemption
from kilnkeeper.memberships import coverage
from kilnkeeper.pricing import BasketLine, evaluate_promos, require_coded_applied
from kilnkeeper.promo_applications import record_applications, release_applications
from kilnkeeper.promos import automatic_rules, find_rule_by_code
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant
from kilnkeeper.waitlist import expire_waitlist, promote_waitlist

STATUSES = ("confirmed", "cancelled", "completed", "no_show")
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


def create_booking(
    store: Store,
    *,
    member_id: int,
    resource_id: int,
    window: Window,
    actor: str,
    quantity: int = 1,
    now: datetime | None = None,
    exclude_waitlist_entry_id: int | None = None,
    series_id: int | None = None,
    occurrence_date: str | None = None,
    request_id: str | None = None,
    promo_codes: list[str] | None = None,
    gift_card: str | None = None,
) -> Booking:
    actor = require_actor(actor)
    request = request_id.strip() if request_id is not None else None
    if request_id is not None and not request:
        raise ValidationError("request_id must not be blank")
    moment = now or now_utc()
    with store.transaction():
        if request is not None:
            prior = store.one("SELECT * FROM bookings WHERE request_id = ?", (request,))
            if prior is not None:
                booking = _from_row(prior)
                recorded_promos = sorted(
                    str(row["code"])
                    for row in store.all(
                        "SELECT code FROM promo_applications WHERE source_type = 'booking'"
                        " AND source_id = ? AND code IS NOT NULL AND status = 'applied'",
                        (booking.id,),
                    )
                )
                requested_promos = sorted(
                    "".join(code.split()).upper() for code in promo_codes or []
                )
                gift_audit = store.one(
                    "SELECT detail FROM audit_log WHERE action = 'booking.gift_tender'"
                    " AND entity_id = ? ORDER BY id DESC LIMIT 1",
                    (booking.id,),
                )
                recorded_gift = (
                    int(json.loads(str(gift_audit["detail"]))["gift_card_id"])
                    if gift_audit is not None
                    else None
                )
                requested_gift = get_card_by_code(store, gift_card).id if gift_card else None
                if (
                    recorded_promos != requested_promos
                    or recorded_gift != requested_gift
                    or booking.member_id != member_id
                    or booking.resource_id != resource_id
                    or booking.window != window
                    or booking.quantity != quantity
                ):
                    raise ConflictError(
                        "request_id was already used for a different booking",
                        details={"request_id": request, "booking_id": booking.id},
                    )
                return booking
        # Lazy sweep: an offered hold past its claim deadline must not
        # block direct bookings until someone runs an explicit sweep.
        # Expiring re-offers freed capacity before we measure the peak;
        # a claiming entry is never expired here because claim checks
        # its own deadline before calling create_booking.
        expire_waitlist(store, actor=actor, now=moment, resource_id=resource_id)
        _member, resource = validate_booking_request(
            store,
            member_id=member_id,
            resource_id=resource_id,
            window=window,
            quantity=quantity,
            moment=moment,
        )
        blocked = maintenance_blockers(store, resource, window)
        if blocked:
            raise ConflictError(
                "resource is under maintenance in that window",
                details={"maintenance_id": blocked[0].id, "reason": blocked[0].reason},
            )
        peak = capacity_peak(store, resource, window, exclude_entry_id=exclude_waitlist_entry_id)
        if peak + quantity > resource.capacity:
            raise ConflictError(
                "resource capacity is exhausted in that window",
                details={"capacity": resource.capacity, "peak_usage": peak},
            )
        check_kiln_loads(store, resource, window)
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
        coded = []
        rules = []
        for code in promo_codes or []:
            rule = find_rule_by_code(store, code)
            if rule is None:
                raise ValidationError(f"no promo rule with code {code!r}")
            coded.append(rule)
            rules.append(rule)
        rules += automatic_rules(store, scope="booking")
        priced = evaluate_promos(
            rules,
            [
                BasketLine(
                    key="booking",
                    scope="booking",
                    amount_cents=price,
                    resource_kind=resource.kind,
                )
            ],
            now=moment,
        )
        require_coded_applied(
            coded,
            priced,
            [
                BasketLine(
                    key="booking", scope="booking", amount_cents=price, resource_kind=resource.kind
                )
            ],
            now=moment,
        )
        promo_discount = sum(item.discount_cents for item in priced)
        price -= promo_discount
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO bookings (member_id, resource_id, starts_at, ends_at, quantity,"
            " status, price_cents, gross_price_cents, covered_minutes, membership_period_id,"
            " created_by, created_at, updated_at, series_id, occurrence_date, request_id,"
            " promo_discount_cents)"
            " VALUES (?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                series_id,
                occurrence_date,
                request,
                promo_discount,
            ),
        )
        booking_id = int(cursor.lastrowid or 0)
        if priced:
            record_applications(
                store,
                priced,
                source_type="booking",
                source_id=booking_id,
                member_id=member_id,
                actor=actor,
                now=moment,
            )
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
        if gift_card is not None:
            if price <= 0:
                raise ValidationError("a free booking needs no gift card tender")
            redemption = redeem_to_member(
                store,
                code=gift_card,
                member_id=member_id,
                amount_cents=price,
                actor=actor,
                now=moment,
            )
            store.audit(
                actor=actor,
                action="booking.gift_tender",
                entity="booking",
                entity_id=booking_id,
                detail={
                    "gift_card_id": redemption.card.id,
                    "payment_id": redemption.payment.id,
                    "amount_cents": price,
                },
            )
        return get_booking(store, booking_id)


def cancel_booking(
    store: Store,
    booking_id: int,
    *,
    actor: str,
    now: datetime | None = None,
    record_series_exception: bool = True,
    offer_to_waitlist: bool = True,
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
        release_applications(
            store,
            source_type="booking",
            source_id=booking_id,
            actor=actor,
            reason="booking cancelled",
        )
        gift_audit = store.one(
            "SELECT detail FROM audit_log WHERE action = 'booking.gift_tender'"
            " AND entity_id = ? ORDER BY id DESC LIMIT 1",
            (booking_id,),
        )
        if gift_audit is not None:
            detail = json.loads(str(gift_audit["detail"]))
            # Net the fee against the reversal: re-debiting the card
            # would fail outright if it was frozen, expired or
            # replaced since the booking was paid.
            reverse_redemption(
                store,
                int(detail["payment_id"]),
                actor=actor,
                reason="booking cancelled",
                now=moment,
                keep_cents=min(fee, int(detail["amount_cents"])),
            )
        if record_series_exception and booking.series_id is not None:
            # Cancelling one occurrence directly is a skip of the series.
            store.execute(
                "INSERT OR IGNORE INTO booking_series_exceptions"
                " (series_id, occurrence_date, kind, booking_id, created_by, created_at)"
                " VALUES (?, ?, 'skip', ?, ?, ?)",
                (
                    booking.series_id,
                    booking.occurrence_date,
                    booking_id,
                    actor,
                    format_instant(moment),
                ),
            )
        # Freed capacity is offered to the waitlist in the same
        # transaction, after expiring stale entries for this resource.
        # A series move is not a cancellation: it suppresses promotion
        # here and promotes once its replacement exists, so the member
        # is not competing with a hold on their own slot.
        if offer_to_waitlist:
            expire_waitlist(store, actor=actor, now=moment, resource_id=booking.resource_id)
            promote_waitlist(store, booking.resource_id, actor=actor, now=moment)
        return get_booking(store, booking_id)


def complete_booking(
    store: Store,
    booking_id: int,
    *,
    actor: str,
    no_show: bool = False,
    now: datetime | None = None,
) -> Booking:
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        booking = get_booking(store, booking_id)
        if booking.status != "confirmed":
            raise ConflictError(f"booking {booking_id} is {booking.status}")
        status = "no_show" if no_show else "completed"
        store.execute(
            "UPDATE bookings SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(moment), booking_id),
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
        # Early release of a future window offers it to the waitlist.
        if booking.window.start > moment:
            expire_waitlist(store, actor=actor, now=moment, resource_id=booking.resource_id)
            promote_waitlist(store, booking.resource_id, actor=actor, now=moment)
        return get_booking(store, booking_id)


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
