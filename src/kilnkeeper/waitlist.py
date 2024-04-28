"""Waitlist for full resources: offer-and-claim, not silent auto-booking.

When capacity frees up, the first fitting entry is offered the slot and
its quantity is held against capacity for a claim window. Claiming runs
the full booking rule set and charges through the normal booking path;
declining or expiring releases the hold and offers the next entry.
Joining is only allowed when the booking is actually blocked by
capacity or maintenance — an entry for an available slot is dead state.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.booking_rules import (
    capacity_peak,
    check_kiln_loads,
    check_member_hands_on,
    maintenance_blockers,
    validate_booking_request,
)
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.members import get_member
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

STATUSES = ("waiting", "offered", "promoted", "declined", "expired", "cancelled")
LIVE_STATUSES = ("waiting", "offered")
OFFER_HOURS = 4
MIN_CLAIM_WINDOW = timedelta(minutes=30)


@dataclass(frozen=True)
class WaitlistEntry:
    id: int
    member_id: int
    resource_id: int
    window: Window
    quantity: int
    status: str
    expires_at: str
    offer_expires_at: str | None
    promoted_booking_id: int | None
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "resource_id": self.resource_id,
            "window": self.window.to_dict(),
            "quantity": self.quantity,
            "status": self.status,
            "expires_at": self.expires_at,
            "offer_expires_at": self.offer_expires_at,
            "promoted_booking_id": self.promoted_booking_id,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


def _from_row(row: sqlite3.Row) -> WaitlistEntry:
    return WaitlistEntry(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        resource_id=int(row["resource_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        quantity=int(row["quantity"]),
        status=str(row["status"]),
        expires_at=str(row["expires_at"]),
        offer_expires_at=row["offer_expires_at"],
        promoted_booking_id=row["promoted_booking_id"],
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
    )


def get_entry(store: Store, entry_id: int) -> WaitlistEntry:
    return _from_row(get_or_404(store, "waitlist entry", entry_id))


def queue_position(store: Store, entry: WaitlistEntry) -> int:
    """1-based position among earlier live entries with overlapping windows.

    Indicative only: promotion fit-skips entries that do not fit the
    freed capacity, so position is not a promise.
    """
    row = store.one(
        "SELECT COUNT(*) AS n FROM waitlist_entries"
        " WHERE resource_id = ? AND status IN ('waiting', 'offered')"
        " AND starts_at < ? AND ? < ends_at"
        " AND (created_at < ? OR (created_at = ? AND id < ?))",
        (
            entry.resource_id,
            format_instant(entry.window.end),
            format_instant(entry.window.start),
            entry.created_at,
            entry.created_at,
            entry.id,
        ),
    )
    return int(row["n"]) + 1 if row is not None else 1


def join_waitlist(
    store: Store,
    *,
    member_id: int,
    resource_id: int,
    window: Window,
    actor: str,
    quantity: int = 1,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> WaitlistEntry:
    """Join the queue for a window that cannot be booked right now.

    Blocked by capacity or maintenance is waitable; every other booking
    rule is checked by the shared validator and refuses the join. If the
    booking would succeed, joining is a conflict: book directly.
    """
    actor = require_actor(actor)
    moment = now or now_utc()
    expiry = expires_at or window.start
    if expiry <= moment:
        raise ValidationError("waitlist expiry must be in the future")
    if expiry > window.start:
        raise ValidationError("waitlist expiry cannot be after the window starts")
    with store.transaction():
        _member, resource = validate_booking_request(
            store,
            member_id=member_id,
            resource_id=resource_id,
            window=window,
            quantity=quantity,
            moment=moment,
        )
        blocked = maintenance_blockers(store, resource, window)
        peak = capacity_peak(store, resource, window)
        kiln_blocked = False
        try:
            check_kiln_loads(store, resource, window)
        except ConflictError:
            kiln_blocked = True
        if not blocked and not kiln_blocked and peak + quantity <= resource.capacity:
            raise ConflictError(
                "capacity is available in that window; book directly",
                details={"capacity": resource.capacity, "peak_usage": peak},
            )
        duplicate = store.one(
            "SELECT id FROM waitlist_entries WHERE member_id = ? AND resource_id = ?"
            " AND starts_at = ? AND ends_at = ? AND quantity = ?"
            " AND status IN ('waiting', 'offered')",
            (
                member_id,
                resource_id,
                format_instant(window.start),
                format_instant(window.end),
                quantity,
            ),
        )
        if duplicate is not None:
            raise ConflictError(
                "member already has a live waitlist entry for that window",
                details={"entry_id": int(duplicate["id"])},
            )
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO waitlist_entries (member_id, resource_id, starts_at, ends_at,"
            " quantity, status, expires_at, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'waiting', ?, ?, ?, ?)",
            (
                member_id,
                resource_id,
                format_instant(window.start),
                format_instant(window.end),
                quantity,
                format_instant(expiry),
                actor,
                stamp,
                stamp,
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="waitlist.joined",
            entity="waitlist_entry",
            entity_id=entry_id,
            detail={"member_id": member_id, "resource_id": resource_id, "quantity": quantity},
        )
        return get_entry(store, entry_id)


def list_entries(
    store: Store,
    *,
    member_id: int | None = None,
    resource_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[WaitlistEntry]:
    builder = ClauseBuilder().eq("member_id", member_id).eq("resource_id", resource_id)
    builder.choice("status", status, STATUSES)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM waitlist_entries{builder.where()} ORDER BY created_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]


def _set_status(
    store: Store,
    entry: WaitlistEntry,
    status: str,
    *,
    actor: str,
    moment: datetime,
    offer_expires_at: str | None = None,
    promoted_booking_id: int | None = None,
    detail: dict[str, object] | None = None,
) -> WaitlistEntry:
    store.execute(
        "UPDATE waitlist_entries SET status = ?, offer_expires_at = ?,"
        " promoted_booking_id = ?, updated_at = ? WHERE id = ?",
        (
            status,
            offer_expires_at,
            promoted_booking_id,
            format_instant(moment),
            entry.id,
        ),
    )
    store.audit(
        actor=actor,
        action=f"waitlist.{status if status != 'promoted' else 'claimed'}",
        entity="waitlist_entry",
        entity_id=entry.id,
        detail={
            "member_id": entry.member_id,
            "resource_id": entry.resource_id,
            "from": entry.status,
            **(detail or {}),
        },
    )
    return get_entry(store, entry.id)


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
