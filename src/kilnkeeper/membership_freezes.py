"""Membership freezes: pause coverage, extend the period end.

Split from :mod:`kilnkeeper.membership_changes` (plan changes and
cancellation); ``membership_changes`` re-exports these names.
Freezing over bookings that already consumed allowance is refused —
the desk cancels or moves them first.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError, require_actor
from kilnkeeper.memberships import (
    MembershipFreeze,
    MembershipPeriod,
    freeze_from_row,
    get_period,
    list_freezes,
    second_precision,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc


def _covered_inside(
    store: Store, period_id: int, window: Window, *, include_completed: bool = False
) -> dict[str, list[int]]:
    """Covered bookings / load items starting inside the window.

    By default only live usage counts (confirmed bookings, active
    loads). ``include_completed`` also counts usage already enjoyed,
    which a freeze must never retroactively cover.
    """
    start, end = format_instant(window.start), format_instant(window.end)
    # Status lists are closed literals chosen here, never caller input;
    # every value that varies is a bound parameter below.
    booking_statuses = (
        "('confirmed', 'completed', 'no_show')" if include_completed else "('confirmed')"
    )
    load_states = (
        "('planned', 'firing', 'cooling', 'unloaded')"
        if include_completed
        else "('planned', 'firing', 'cooling')"
    )
    bookings = store.all(
        "SELECT id FROM bookings WHERE membership_period_id = ? AND covered_minutes > 0"
        f" AND status IN {booking_statuses} AND starts_at >= ? AND starts_at < ? ORDER BY id",
        (period_id, start, end),
    )
    items = store.all(
        "SELECT i.id AS id FROM kiln_load_items i JOIN kiln_loads l ON l.id = i.load_id"
        " WHERE i.membership_period_id = ? AND i.covered_units > 0"
        f" AND l.state IN {load_states}"
        " AND l.starts_at >= ? AND l.starts_at < ? ORDER BY i.id",
        (period_id, start, end),
    )
    return {
        "booking_ids": [int(row["id"]) for row in bookings],
        "load_item_ids": [int(row["id"]) for row in items],
    }


def _refuse_future_covered(
    store: Store, period: MembershipPeriod, effective: datetime, *, action: str
) -> None:
    """Refuse cancel/change while future covered usage would stay free.

    The refund buys back the unelapsed term; bookings and load items
    already priced with this period's allowance would otherwise keep
    their coverage at net zero on top of the refund. The desk cancels
    or moves them first, exactly as with a freeze.
    """
    start = max(effective, period.window.start)
    if start >= period.window.end:
        return
    covered = _covered_inside(store, period.id, Window(start, period.window.end))
    if covered["booking_ids"] or covered["load_item_ids"]:
        raise ConflictError(
            f"cannot {action} period {period.id}: covered bookings or kiln loads"
            " start after the effective instant; cancel or move them first",
            details=covered,  # type: ignore[arg-type]
        )


def freeze_period(
    store: Store,
    period_id: int,
    window: Window,
    *,
    reason: str,
    actor: str,
    at: datetime | None = None,
) -> MembershipFreeze:
    """Freeze a future window; retroactive freezes are refused.

    A freeze declared after the fact would extend the period for time
    the member already had available — up to the whole freeze
    allowance for free — so the window must start at or after ``at``
    (default: now), and must not contain covered usage already enjoyed.
    """
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("a freeze needs a reason")
    moment = second_precision(at or now_utc())
    window = Window(second_precision(window.start), second_precision(window.end))
    if window.start < moment:
        raise ValidationError(
            "a freeze must start in the future; retroactive freezes are refused",
            details={"freeze_start": format_instant(window.start), "at": format_instant(moment)},
        )
    with store.transaction():
        period = get_period(store, period_id)
        if period.status != "active":
            raise StateTransitionError(f"period {period_id} is {period.status}, cannot freeze")
        if window.start < period.window.start or window.end > period.window.end:
            raise ValidationError("a freeze must lie inside the membership period")
        existing = list_freezes(store, period_id)
        for freeze in existing:
            effective = (
                Window(freeze.window.start, freeze.effective_end)
                if freeze.effective_end > freeze.window.start
                else None
            )
            if effective is not None and effective.overlaps(window):
                raise ConflictError(
                    "freeze overlaps an existing freeze",
                    details={"freeze_id": freeze.id},
                )
        frozen_so_far = sum(
            (freeze.effective_end - freeze.window.start for freeze in existing),
            timedelta(0),
        )
        if frozen_so_far + window.duration > timedelta(days=period.max_freeze_days):
            raise ConflictError(
                "freeze would exceed the plan's freeze allowance",
                details={
                    "max_freeze_days": period.max_freeze_days,
                    "already_frozen_days": frozen_so_far.days,
                },
            )
        covered = _covered_inside(store, period_id, window, include_completed=True)
        if covered["booking_ids"] or covered["load_item_ids"]:
            raise ConflictError(
                "covered bookings or kiln loads start inside the freeze window;"
                " cancel or move them first",
                details=covered,  # type: ignore[arg-type]
            )
        new_end = period.window.end + window.duration
        clash = store.one(
            "SELECT id FROM membership_periods WHERE member_id = ? AND id != ?"
            " AND status != 'cancelled' AND starts_at < ? AND ? < ends_at"
            " ORDER BY starts_at, id",
            (
                period.member_id,
                period_id,
                format_instant(new_end),
                format_instant(period.window.end),
            ),
        )
        if clash is not None:
            raise ConflictError(
                "extending the period for this freeze would collide with the next period",
                details={"period_id": int(clash["id"])},
            )
        cursor = store.execute(
            "INSERT INTO membership_freezes (period_id, starts_at, ends_at, reason,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                period_id,
                format_instant(window.start),
                format_instant(window.end),
                cleaned,
                actor,
                format_instant(now_utc()),
            ),
        )
        freeze_id = int(cursor.lastrowid or 0)
        store.execute(
            "UPDATE membership_periods SET ends_at = ?, updated_at = ? WHERE id = ?",
            (format_instant(new_end), format_instant(now_utc()), period_id),
        )
        store.audit(
            actor=actor,
            action="membership.frozen",
            entity="membership_period",
            entity_id=period_id,
            detail={
                "freeze_id": freeze_id,
                "reason": cleaned,
                "new_ends_at": format_instant(new_end),
            },
        )
        row = store.one("SELECT * FROM membership_freezes WHERE id = ?", (freeze_id,))
        assert row is not None  # just inserted in this transaction
        return freeze_from_row(row)


def unfreeze_period(
    store: Store,
    period_id: int,
    *,
    actor: str,
    at: datetime | None = None,
) -> MembershipFreeze:
    """Lift the current (or next) freeze early; the end re-truncates."""
    actor = require_actor(actor)
    moment = second_precision(at or now_utc())
    with store.transaction():
        period = get_period(store, period_id)
        if period.status != "active":
            raise StateTransitionError(f"period {period_id} is {period.status}, cannot unfreeze")
        candidates = [
            freeze
            for freeze in list_freezes(store, period_id)
            if freeze.lifted_at is None and freeze.window.end > moment
        ]
        if not candidates:
            raise StateTransitionError(f"period {period_id} is not frozen")
        freeze = candidates[0]
        if moment <= freeze.window.start:
            # Cancelling a freeze that has not started yet gives back all
            # of its extension.
            lifted_at = freeze.window.start
            give_back = freeze.window.duration
        else:
            lifted_at = moment
            give_back = freeze.window.end - moment
        new_end = period.window.end - give_back
        store.execute(
            "UPDATE membership_freezes SET lifted_at = ? WHERE id = ?",
            (format_instant(lifted_at), freeze.id),
        )
        store.execute(
            "UPDATE membership_periods SET ends_at = ?, updated_at = ? WHERE id = ?",
            (format_instant(new_end), format_instant(now_utc()), period_id),
        )
        store.audit(
            actor=actor,
            action="membership.unfrozen",
            entity="membership_period",
            entity_id=period_id,
            detail={"freeze_id": freeze.id, "new_ends_at": format_instant(new_end)},
        )
        row = store.one("SELECT * FROM membership_freezes WHERE id = ?", (freeze.id,))
        assert row is not None  # updated in this transaction
        return freeze_from_row(row)
