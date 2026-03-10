"""Booking cancellation and completion.

Split from :mod:`kilnkeeper.bookings` (creation); ``bookings``
re-exports these names. Cancelling inside 24 hours keeps a 50% fee;
the original charge is voided and replaced, allowance and gift
tender are released, and the waitlist is offered the freed slot.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from kilnkeeper.allowance import release_allowance
from kilnkeeper.billing import create_charge, find_source_charge, void_charge
from kilnkeeper.booking_model import Booking, get_booking
from kilnkeeper.errors import ConflictError, require_actor
from kilnkeeper.gift_redemption import reverse_redemption
from kilnkeeper.promo_applications import release_applications
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc
from kilnkeeper.waitlist import expire_waitlist, promote_waitlist

LATE_CANCEL_WINDOW = timedelta(hours=24)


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
        if moment >= booking.window.end:
            raise ConflictError(f"booking {booking_id} has ended; complete it or mark no-show")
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
        if moment < booking.window.start:
            raise ConflictError(
                f"booking {booking_id} has not started yet; it cannot be "
                + ("no-show" if no_show else "completed")
            )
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
