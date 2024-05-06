"""Claiming a waitlist offer: the bridge back into normal bookings.

Kept apart from :mod:`kilnkeeper.waitlist` so the booking module can
trigger promotion on cancellation without an import cycle. A claim
re-validates every booking rule, excluding the entry's own hold; on
failure the entry returns to waiting and the freed hold is re-scanned.
That state change must survive the error the caller sees, so failures
are recorded, committed, and only then re-raised.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.bookings import Booking, create_booking
from kilnkeeper.errors import KilnkeeperError, StateTransitionError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import now_utc, parse_instant
from kilnkeeper.waitlist import _set_status, get_entry, promote_waitlist


def claim_entry(store: Store, entry_id: int, *, actor: str, now: datetime | None = None) -> Booking:
    """Claim an offered entry, creating its booking and charge once."""
    actor = require_actor(actor)
    moment = now or now_utc()
    failure: KilnkeeperError | None = None
    booking: Booking | None = None
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "offered":
            raise StateTransitionError(
                f"a {entry.status} waitlist entry cannot be claimed",
                details={"entry_id": entry_id, "status": entry.status},
            )
        if entry.offer_expires_at is not None and parse_instant(entry.offer_expires_at) <= moment:
            _set_status(store, entry, "expired", actor=actor, moment=moment)
            promote_waitlist(store, entry.resource_id, actor=actor, now=moment)
            failure = StateTransitionError(
                "the claim window for this offer has expired",
                details={"entry_id": entry_id, "status": "expired"},
            )
        else:
            try:
                with store.savepoint("waitlist_claim"):
                    booking = create_booking(
                        store,
                        member_id=entry.member_id,
                        resource_id=entry.resource_id,
                        window=entry.window,
                        quantity=entry.quantity,
                        actor=actor,
                        now=moment,
                        exclude_waitlist_entry_id=entry.id,
                    )
            except KilnkeeperError as error:
                # Not the member's fault (paused account, new
                # maintenance): back to waiting, re-scan the freed hold.
                _set_status(store, entry, "waiting", actor=actor, moment=moment)
                promote_waitlist(store, entry.resource_id, actor=actor, now=moment)
                failure = error
            else:
                _set_status(
                    store,
                    entry,
                    "promoted",
                    actor=actor,
                    moment=moment,
                    promoted_booking_id=booking.id,
                    detail={"booking_id": booking.id, "price_cents": booking.price_cents},
                )
    if failure is not None:
        raise failure
    if booking is None:  # pragma: no cover - failure covers every other path
        raise StateTransitionError("claim produced no booking")
    return booking
