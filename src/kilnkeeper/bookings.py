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
from datetime import datetime

from kilnkeeper.allowance import consume_allowance
from kilnkeeper.billing import create_charge
from kilnkeeper.booking_model import STATUSES as STATUSES  # re-export
from kilnkeeper.booking_model import Booking as Booking  # re-export
from kilnkeeper.booking_model import booking_from_row as _from_row
from kilnkeeper.booking_model import booking_from_row as booking_from_row  # re-export
from kilnkeeper.booking_model import get_booking as get_booking  # re-export
from kilnkeeper.booking_model import list_bookings as list_bookings  # re-export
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
from kilnkeeper.gift_redemption import redeem_to_member
from kilnkeeper.memberships import coverage
from kilnkeeper.pricing import BasketLine, evaluate_promos, require_coded_applied
from kilnkeeper.promo_applications import record_applications
from kilnkeeper.promos import automatic_rules, find_rule_by_code
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc
from kilnkeeper.waitlist import expire_waitlist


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


from kilnkeeper.booking_cancel import LATE_CANCEL_WINDOW as LATE_CANCEL_WINDOW  # noqa: E402
from kilnkeeper.booking_cancel import cancel_booking as cancel_booking  # noqa: E402
from kilnkeeper.booking_cancel import complete_booking as complete_booking  # noqa: E402
