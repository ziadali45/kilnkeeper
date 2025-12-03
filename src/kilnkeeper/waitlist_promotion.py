"""Waitlist promotion: offer, expire and decline entries.

Split from :mod:`kilnkeeper.waitlist` (entry records and joining);
``waitlist`` re-exports these names.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.booking_rules import (
    capacity_peak,
    check_kiln_loads,
    check_member_hands_on,
    maintenance_blockers,
)
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.query import ClauseBuilder
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant
from kilnkeeper.waitlist import (
    LIVE_STATUSES,
    MIN_CLAIM_WINDOW,
    OFFER_HOURS,
    WaitlistEntry,
    _from_row,
    _set_status,
    get_entry,
)


def cancel_entry(
    store: Store, entry_id: int, *, actor: str, now: datetime | None = None
) -> WaitlistEntry:
    """Cancel a waiting or offered entry and re-scan for promotion."""
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status not in LIVE_STATUSES:
            raise StateTransitionError(
                f"a {entry.status} waitlist entry cannot be cancelled",
                details={"entry_id": entry_id, "status": entry.status},
            )
        cancelled = _set_status(store, entry, "cancelled", actor=actor, moment=moment)
        if entry.status == "offered":
            promote_waitlist(store, entry.resource_id, actor=actor, now=moment)
        return cancelled


def _fits_now(store: Store, entry: WaitlistEntry, moment: datetime) -> bool:
    """Whether an entry could be offered its slot right now."""
    if entry.window.start <= moment:
        return False
    member = get_member(store, entry.member_id)
    if member.status != "active":
        return False
    resource = get_resource(store, entry.resource_id)
    if not resource.is_bookable:
        return False
    if maintenance_blockers(store, resource, entry.window):
        return False
    try:
        check_kiln_loads(store, resource, entry.window)
        check_member_hands_on(store, entry.member_id, resource, entry.window)
    except ConflictError:
        return False
    peak = capacity_peak(store, resource, entry.window)
    return peak + entry.quantity <= resource.capacity


def promote_waitlist(
    store: Store,
    resource_id: int,
    *,
    actor: str,
    now: datetime | None = None,
    offer_hours: int = OFFER_HOURS,
) -> list[WaitlistEntry]:
    """Offer freed capacity FIFO, fit-skipping entries that do not fit.

    Skipped entries stay waiting; their ids are recorded in the audit
    detail of each offer so queue-jumping always has an answer. An entry
    whose claim window would be under 30 minutes expires instead of
    receiving a fake offer. Multiple offers may be outstanding while
    their combined holds still fit capacity.
    """
    actor = require_actor(actor)
    if offer_hours < 1:
        raise ValidationError("offer_hours must be at least 1")
    moment = now or now_utc()
    offered: list[WaitlistEntry] = []
    with store.transaction():
        while True:
            rows = store.all(
                "SELECT * FROM waitlist_entries WHERE resource_id = ?"
                " AND status = 'waiting' ORDER BY created_at, id",
                (resource_id,),
            )
            waiting = [_from_row(row) for row in rows]
            skipped: list[int] = []
            progressed = False
            for entry in waiting:
                if entry.window.start <= moment or parse_instant(entry.expires_at) <= moment:
                    _set_status(store, entry, "expired", actor=actor, moment=moment)
                    progressed = True
                    continue
                if not _fits_now(store, entry, moment):
                    skipped.append(entry.id)
                    continue
                deadline = min(moment + timedelta(hours=offer_hours), entry.window.start)
                if deadline - moment < MIN_CLAIM_WINDOW:
                    _set_status(store, entry, "expired", actor=actor, moment=moment)
                    progressed = True
                    continue
                offered.append(
                    _set_status(
                        store,
                        entry,
                        "offered",
                        actor=actor,
                        moment=moment,
                        offer_expires_at=format_instant(deadline),
                        detail={"skipped_entry_ids": skipped},
                    )
                )
                progressed = True
                break
            if not progressed:
                return offered


def expire_waitlist(
    store: Store,
    *,
    actor: str,
    now: datetime | None = None,
    resource_id: int | None = None,
) -> list[WaitlistEntry]:
    """Expire stale entries, then re-scan affected resources.

    Waiting entries past their expiry or window start expire; offered
    entries past their claim deadline expire (they had their turn).
    Idempotent: a second sweep at the same instant changes nothing.
    """
    actor = require_actor(actor)
    moment = now or now_utc()
    expired: list[WaitlistEntry] = []
    affected: set[int] = set()
    with store.transaction():
        builder = ClauseBuilder().eq("resource_id", resource_id)
        builder.raw("status IN ('waiting', 'offered')")
        rows = store.all(
            f"SELECT * FROM waitlist_entries{builder.where()} ORDER BY created_at, id",
            builder.params,
        )
        for row in rows:
            entry = _from_row(row)
            stale = (
                entry.window.start <= moment
                or parse_instant(entry.expires_at) <= moment
                or (
                    entry.offer_expires_at is not None
                    and parse_instant(entry.offer_expires_at) <= moment
                )
            )
            if stale:
                expired.append(_set_status(store, entry, "expired", actor=actor, moment=moment))
                affected.add(entry.resource_id)
        for affected_id in sorted(affected):
            promote_waitlist(store, affected_id, actor=actor, now=moment)
    return expired


def decline_entry(
    store: Store, entry_id: int, *, actor: str, now: datetime | None = None
) -> WaitlistEntry:
    """Decline an offer; the freed hold is re-offered in the same transaction."""
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "offered":
            raise StateTransitionError(
                f"a {entry.status} waitlist entry cannot be declined",
                details={"entry_id": entry_id, "status": entry.status},
            )
        declined = _set_status(store, entry, "declined", actor=actor, moment=moment)
        promote_waitlist(store, entry.resource_id, actor=actor, now=moment)
        return declined
