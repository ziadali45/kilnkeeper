"""Membership periods: one member's purchased term, terms snapshotted.

A period is ``[starts_at, ends_at)`` with the plan terms copied at sale
time, so plan edits never rewrite what a member bought. Included wheel
minutes and firing units live in the allowance ledger
(:mod:`kilnkeeper.allowance`); selling a period grants them and raises
the plan-fee charge in the same transaction.

Coverage is judged at the booking or load start, not at creation time,
and a period frozen at that instant does not cover. Partial coverage is
normal: pricing covers what the allowance can and charges the remainder.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.allowance import ALLOWANCES, allowance_balance, record_allowance_event
from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.gift_redemption import redeem_to_member
from kilnkeeper.members import get_member
from kilnkeeper.membership_model import PERIOD_STATUSES as PERIOD_STATUSES  # re-export
from kilnkeeper.membership_model import MembershipFreeze as MembershipFreeze  # re-export
from kilnkeeper.membership_model import MembershipPeriod as MembershipPeriod  # re-export
from kilnkeeper.membership_model import freeze_from_row as freeze_from_row  # re-export
from kilnkeeper.membership_model import frozen_at, period_from_row
from kilnkeeper.membership_model import get_period as get_period  # re-export
from kilnkeeper.membership_model import list_freezes as list_freezes  # re-export
from kilnkeeper.membership_model import second_precision as second_precision
from kilnkeeper.membership_plans import get_plan
from kilnkeeper.pricing import BasketLine, evaluate_promos, require_coded_applied
from kilnkeeper.promos import automatic_rules, find_rule_by_code
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def sell_period(
    store: Store,
    *,
    member_id: int,
    plan_id: int,
    actor: str,
    starts_at: datetime | None = None,
    promo_codes: list[str] | None = None,
    gift_card: str | None = None,
) -> MembershipPeriod:
    """Sell one period: snapshot terms, grant allowance, charge the fee.

    Backdated starts are allowed (the desk catching up paperwork), but
    consumption only ever applies to bookings/loads priced after the sale:
    already-charged bookings are never retro-covered. One membership at a
    time — overlapping a non-cancelled period is a conflict.
    """
    actor = require_actor(actor)
    start = second_precision(starts_at or now_utc())
    with store.transaction():
        member = get_member(store, member_id)
        if member.status == "left":
            raise ConflictError(f"member {member_id} has left the studio and cannot buy")
        plan = get_plan(store, plan_id)
        if plan.status != "active":
            raise ConflictError(f"plan {plan_id} is retired and cannot be sold")
        end = start + timedelta(days=plan.period_days)
        clash = store.one(
            "SELECT id FROM membership_periods WHERE member_id = ? AND status != 'cancelled'"
            " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
            (member_id, format_instant(end), format_instant(start)),
        )
        if clash is not None:
            raise ConflictError(
                "member already holds a membership period overlapping that window",
                details={"period_id": int(clash["id"])},
            )
        coded = []
        rules = []
        for code in promo_codes or []:
            rule = find_rule_by_code(store, code)
            if rule is None:
                raise ValidationError(f"no promo rule with code {code!r}")
            coded.append(rule)
            rules.append(rule)
        rules += automatic_rules(store, scope="membership")
        priced = evaluate_promos(
            rules,
            [BasketLine(key="membership", scope="membership", amount_cents=plan.price_cents)],
            now=start,
        )
        require_coded_applied(
            coded,
            priced,
            [BasketLine(key="membership", scope="membership", amount_cents=plan.price_cents)],
            now=start,
        )
        promo_discount = sum(item.discount_cents for item in priced)
        net_price = plan.price_cents - promo_discount
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO membership_periods (member_id, plan_id, price_cents, period_days,"
            " included_wheel_minutes, included_firing_units, max_freeze_days, grace_days,"
            " starts_at, ends_at, status, created_by, created_at, updated_at,"
            " list_price_cents, promo_discount_cents)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)",
            (
                member_id,
                plan_id,
                net_price,
                plan.period_days,
                plan.included_wheel_minutes,
                plan.included_firing_units,
                plan.max_freeze_days,
                plan.grace_days,
                format_instant(start),
                format_instant(end),
                actor,
                stamp,
                stamp,
                plan.price_cents,
                promo_discount,
            ),
        )
        period_id = int(cursor.lastrowid or 0)
        if priced:
            # Inline: promo_applications imports applicable_period from
            # this module, so a top-level import would be circular.
            from kilnkeeper.promo_applications import record_applications

            record_applications(
                store,
                priced,
                source_type="membership_period",
                source_id=period_id,
                member_id=member_id,
                actor=actor,
                now=start,
            )
        for allowance, grant in (
            ("wheel_minutes", plan.included_wheel_minutes),
            ("firing_units", plan.included_firing_units),
        ):
            if grant > 0:
                record_allowance_event(
                    store,
                    period_id=period_id,
                    allowance=allowance,
                    kind="grant",
                    amount=grant,
                    actor=actor,
                    note=f"plan: {plan.name}",
                )
        if net_price > 0:
            create_charge(
                store,
                member_id=member_id,
                kind="membership",
                amount_cents=net_price,
                description=f"membership plan: {plan.name}",
                actor=actor,
                source_type="membership_period",
                source_id=period_id,
            )
        store.audit(
            actor=actor,
            action="membership.sold",
            entity="membership_period",
            entity_id=period_id,
            detail={"member_id": member_id, "plan_id": plan_id, "price_cents": net_price},
        )
        if gift_card is not None:
            if net_price <= 0:
                raise ValidationError("a free membership needs no gift card tender")
            redeem_to_member(
                store, code=gift_card, member_id=member_id, amount_cents=net_price, actor=actor
            )
        return get_period(store, period_id)


def renew_period(
    store: Store,
    *,
    member_id: int,
    actor: str,
    plan_id: int | None = None,
    starts_at: datetime | None = None,
) -> MembershipPeriod:
    """Renew from the member's latest period; fresh allowance, no rollover."""
    actor = require_actor(actor)
    get_member(store, member_id)
    row = store.one(
        "SELECT * FROM membership_periods WHERE member_id = ? AND status != 'cancelled'"
        " ORDER BY ends_at DESC, id DESC",
        (member_id,),
    )
    if row is None:
        raise ConflictError(f"member {member_id} has no membership period to renew")
    previous = period_from_row(row)
    return sell_period(
        store,
        member_id=member_id,
        plan_id=plan_id if plan_id is not None else previous.plan_id,
        actor=actor,
        starts_at=starts_at if starts_at is not None else previous.window.end,
    )


def period_at(store: Store, member_id: int, instant: datetime) -> MembershipPeriod | None:
    """The non-cancelled period containing ``instant``, frozen or not."""
    moment = format_instant(second_precision(instant))
    row = store.one(
        "SELECT * FROM membership_periods WHERE member_id = ? AND status = 'active'"
        " AND starts_at <= ? AND ? < ends_at ORDER BY starts_at, id",
        (member_id, moment, moment),
    )
    return None if row is None else period_from_row(row)


def grace_period_at(store: Store, member_id: int, instant: datetime) -> MembershipPeriod | None:
    """The period whose post-term grace window contains ``instant``."""
    moment = format_instant(second_precision(instant))
    row = store.one(
        "SELECT * FROM membership_periods WHERE member_id = ? AND status = 'active'"
        " AND grace_days > 0 AND datetime(ends_at) <= datetime(?)"
        " AND datetime(?) < datetime(ends_at, '+' || grace_days || ' days')"
        " ORDER BY ends_at DESC, id DESC",
        (member_id, moment, moment),
    )
    return None if row is None else period_from_row(row)


def applicable_period(store: Store, member_id: int, instant: datetime) -> MembershipPeriod | None:
    """The period that covers pricing at ``instant``: containing, not frozen.

    A period inside its grace window still covers (allowance remains
    usable); a newer containing period always wins over an older grace.
    """
    period = period_at(store, member_id, instant)
    if period is None:
        return grace_period_at(store, member_id, instant)
    if frozen_at(store, period.id, instant):
        return None
    return period


def coverage(
    store: Store, *, member_id: int, instant: datetime, allowance: str, wanted: int
) -> tuple[MembershipPeriod | None, int]:
    """How much of ``wanted`` the member's allowance covers at ``instant``."""
    if wanted <= 0:
        return None, 0
    period = applicable_period(store, member_id, instant)
    if period is None:
        return None, 0
    remaining = allowance_balance(store, period.id, allowance)
    return period, max(0, min(remaining, wanted))


def list_periods(
    store: Store,
    *,
    member_id: int | None = None,
    status: str | None = None,
    expiring_within_days: int | None = None,
    at: datetime | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[MembershipPeriod]:
    if member_id is not None:
        get_member(store, member_id)
    builder = ClauseBuilder().eq("member_id", member_id)
    builder.choice("status", status, PERIOD_STATUSES)
    if expiring_within_days is not None:
        if expiring_within_days < 0:
            raise ValidationError("expiring_within_days must not be negative")
        moment = second_precision(at or now_utc())
        builder.raw(
            "status = 'active' AND ends_at > ? AND ends_at <= ?",
            format_instant(moment),
            format_instant(moment + timedelta(days=expiring_within_days)),
        )
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM membership_periods{builder.where()} ORDER BY ends_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [period_from_row(row) for row in rows]


def membership_status(
    store: Store, member_id: int, *, at: datetime | None = None
) -> dict[str, object]:
    """Period, freeze state and remaining allowance for a member at ``at``."""
    get_member(store, member_id)
    moment = second_precision(at or now_utc())
    period = period_at(store, member_id, moment)
    in_grace = False
    if period is None:
        period = grace_period_at(store, member_id, moment)
        in_grace = period is not None
    if period is None:
        return {
            "member_id": member_id,
            "at": format_instant(moment),
            "period": None,
            "frozen": False,
            "in_grace": False,
            "remaining": {allowance: 0 for allowance in ALLOWANCES},
            "days_left": 0,
        }
    coverage_end = period.grace_end if in_grace else period.window.end
    remaining_seconds = int((coverage_end - moment).total_seconds())
    return {
        "member_id": member_id,
        "at": format_instant(moment),
        "period": period.to_dict(),
        "frozen": frozen_at(store, period.id, moment),
        "in_grace": in_grace,
        "remaining": {
            allowance: allowance_balance(store, period.id, allowance) for allowance in ALLOWANCES
        },
        "days_left": remaining_seconds // 86400,
    }
