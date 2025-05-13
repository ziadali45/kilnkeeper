"""Membership changes after sale: freezes, plan changes, cancellation.

A freeze pauses coverage and extends the period end by the frozen
length, so allowance does not expire while the member is away. Freezing
over bookings that already consumed allowance is refused — the desk
cancels or moves them first — because coverage was judged when those
bookings were priced and silently un-covering them would rewrite a
charge the member already accepted.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction

from kilnkeeper.allowance import ALLOWANCES, adjust_allowance, allowance_balance
from kilnkeeper.billing import create_charge, find_source_charge
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.membership_plans import get_plan
from kilnkeeper.memberships import (
    MembershipFreeze,
    MembershipPeriod,
    freeze_from_row,
    get_period,
    list_freezes,
    second_precision,
    sell_period,
)
from kilnkeeper.promo_applications import release_applications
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


def _prorated_refund_cents(period: MembershipPeriod, effective: datetime) -> int:
    """Price share of the unelapsed term, rounded half-up to a cent."""
    total_seconds = int((period.window.end - period.window.start).total_seconds())
    remaining_seconds = int((period.window.end - effective).total_seconds())
    remaining_seconds = max(0, min(remaining_seconds, total_seconds))
    return (2 * period.price_cents * remaining_seconds + total_seconds) // (2 * total_seconds)


def _already_refunded(store: Store, period_id: int) -> bool:
    return (
        find_source_charge(
            store, source_type="membership_period", source_id=period_id, kind="adjustment"
        )
        is not None
    )


def change_plan(
    store: Store,
    period_id: int,
    *,
    new_plan_id: int,
    actor: str,
    at: datetime | None = None,
) -> MembershipPeriod:
    """Move a member to a new plan mid-period, refunding the unelapsed term.

    The old period truncates at the effective instant and the new one
    starts there at full price. Unused allowance carries over capped at
    the new plan's grant for that allowance; consumed allowance is never
    clawed back. The refund is a sourced negative adjustment, so a
    retried change cannot refund twice.
    """
    actor = require_actor(actor)
    effective = second_precision(at or now_utc())
    with store.transaction():
        period = get_period(store, period_id)
        if period.status != "active":
            raise StateTransitionError(f"period {period_id} is {period.status}, cannot change")
        if not period.window.start < effective < period.window.end:
            raise ValidationError("plan change must take effect inside the current period")
        if _already_refunded(store, period_id):
            raise ConflictError(f"period {period_id} already had a refund adjustment")
        new_plan = get_plan(store, new_plan_id)
        if new_plan.status != "active":
            raise ConflictError(f"plan {new_plan_id} is retired and cannot be sold")
        _refuse_future_covered(store, period, effective, action="change")
        unused = {
            allowance: max(0, allowance_balance(store, period_id, allowance))
            for allowance in ALLOWANCES
        }
        refund = _prorated_refund_cents(period, effective)
        # Truncation ends the old plan outright: no grace tail, or its
        # allowance would shadow/stranding against the new period.
        store.execute(
            "UPDATE membership_periods SET ends_at = ?, grace_days = 0,"
            " updated_at = ? WHERE id = ?",
            (format_instant(effective), format_instant(now_utc()), period_id),
        )
        new_period = sell_period(
            store,
            member_id=period.member_id,
            plan_id=new_plan_id,
            actor=actor,
            starts_at=effective,
        )
        for allowance in ALLOWANCES:
            carry = min(unused[allowance], new_period.grant_for(allowance))
            if carry > 0:
                adjust_allowance(
                    store,
                    period_id=period_id,
                    allowance=allowance,
                    amount=-carry,
                    actor=actor,
                    note=f"carried to period {new_period.id} on plan change",
                )
                adjust_allowance(
                    store,
                    period_id=new_period.id,
                    allowance=allowance,
                    amount=carry,
                    actor=actor,
                    note=f"carried from period {period_id} on plan change",
                )
        if refund > 0:
            create_charge(
                store,
                member_id=period.member_id,
                kind="adjustment",
                amount_cents=-refund,
                description=f"plan change refund for period {period_id}",
                actor=actor,
                source_type="membership_period",
                source_id=period_id,
            )
        release_applications(
            store,
            source_type="membership_period",
            source_id=period_id,
            actor=actor,
            reason="plan changed",
        )
        store.audit(
            actor=actor,
            action="membership.plan_changed",
            entity="membership_period",
            entity_id=period_id,
            detail={"new_period_id": new_period.id, "refund_cents": refund},
        )
        return new_period


def cancel_period(
    store: Store,
    period_id: int,
    *,
    reason: str,
    actor: str,
    at: datetime | None = None,
) -> MembershipPeriod:
    """Cancel a period outright with a prorated refund, floored at zero.

    The refund is the unelapsed term's price share, reduced by the value
    of allowance consumed beyond the elapsed fraction — a member who used
    most of the included minutes in the first week does not also get most
    of the money back. Consumption already recorded stands. Future
    covered bookings or load items refuse the cancellation outright:
    they were priced with this period's allowance and would otherwise
    stay free on top of the refund.
    """
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("cancelling a membership needs a reason")
    effective = second_precision(at or now_utc())
    with store.transaction():
        period = get_period(store, period_id)
        if period.status != "active":
            raise StateTransitionError(f"period {period_id} is {period.status}, cannot cancel")
        if effective >= period.window.end:
            raise StateTransitionError(f"period {period_id} has already expired")
        if _already_refunded(store, period_id):
            raise ConflictError(f"period {period_id} already had a refund adjustment")
        _refuse_future_covered(store, period, effective, action="cancel")
        total_seconds = int((period.window.end - period.window.start).total_seconds())
        elapsed_seconds = int((effective - period.window.start).total_seconds())
        elapsed = Fraction(max(0, elapsed_seconds), total_seconds)
        excess = Fraction(0)
        for allowance in ALLOWANCES:
            grant = period.grant_for(allowance)
            if grant <= 0:
                continue
            consumed = grant - allowance_balance(store, period_id, allowance)
            excess = max(excess, Fraction(max(0, consumed), grant) - elapsed)
        reduction = int(period.price_cents * excess + Fraction(1, 2))
        refund = max(0, _prorated_refund_cents(period, effective) - reduction)
        store.execute(
            "UPDATE membership_periods SET status = 'cancelled', cancelled_at = ?,"
            " cancel_reason = ?, updated_at = ? WHERE id = ?",
            (format_instant(effective), cleaned, format_instant(now_utc()), period_id),
        )
        if refund > 0:
            create_charge(
                store,
                member_id=period.member_id,
                kind="adjustment",
                amount_cents=-refund,
                description=f"membership cancellation refund: {cleaned}",
                actor=actor,
                source_type="membership_period",
                source_id=period_id,
            )
        release_applications(
            store,
            source_type="membership_period",
            source_id=period_id,
            actor=actor,
            reason="membership cancelled",
        )
        store.audit(
            actor=actor,
            action="membership.cancelled",
            entity="membership_period",
            entity_id=period_id,
            detail={"reason": cleaned, "refund_cents": refund},
        )
        return get_period(store, period_id)
