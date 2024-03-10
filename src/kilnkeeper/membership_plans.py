"""Membership plans: the sellable templates periods are sold from.

A plan is a template, never a live entitlement. Selling a period snapshots
the plan's terms onto the period row (see :mod:`kilnkeeper.memberships`),
so retiring or repricing a plan can never rewrite what a member already
bought. Retiring a plan only blocks new sales.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

PLAN_STATUSES = ("active", "retired")
MAX_PERIOD_DAYS = 366
MAX_GRACE_DAYS = 90


@dataclass(frozen=True)
class MembershipPlan:
    id: int
    name: str
    price_cents: int
    period_days: int
    included_wheel_minutes: int
    included_firing_units: int
    max_freeze_days: int
    grace_days: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "price_cents": self.price_cents,
            "price": format_cents(self.price_cents),
            "period_days": self.period_days,
            "included_wheel_minutes": self.included_wheel_minutes,
            "included_firing_units": self.included_firing_units,
            "max_freeze_days": self.max_freeze_days,
            "grace_days": self.grace_days,
            "status": self.status,
        }


def plan_from_row(row: sqlite3.Row) -> MembershipPlan:
    return MembershipPlan(
        id=int(row["id"]),
        name=str(row["name"]),
        price_cents=int(row["price_cents"]),
        period_days=int(row["period_days"]),
        included_wheel_minutes=int(row["included_wheel_minutes"]),
        included_firing_units=int(row["included_firing_units"]),
        max_freeze_days=int(row["max_freeze_days"]),
        grace_days=int(row["grace_days"]),
        status=str(row["status"]),
    )


def get_plan(store: Store, plan_id: int) -> MembershipPlan:
    return plan_from_row(get_or_404(store, "membership plan", plan_id))


def create_plan(
    store: Store,
    *,
    name: str,
    price_cents: int,
    period_days: int,
    actor: str,
    included_wheel_minutes: int = 0,
    included_firing_units: int = 0,
    max_freeze_days: int = 0,
    grace_days: int = 0,
) -> MembershipPlan:
    actor = require_actor(actor)
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError("plan name must not be blank")
    if price_cents < 0:
        raise ValidationError("plan price must not be negative")
    if not 1 <= period_days <= MAX_PERIOD_DAYS:
        raise ValidationError(f"period_days must be between 1 and {MAX_PERIOD_DAYS}")
    if included_wheel_minutes < 0 or included_firing_units < 0:
        raise ValidationError("included allowances must not be negative")
    if max_freeze_days < 0:
        raise ValidationError("max_freeze_days must not be negative")
    if max_freeze_days > period_days:
        raise ValidationError("max_freeze_days cannot exceed the period length")
    if not 0 <= grace_days <= MAX_GRACE_DAYS:
        raise ValidationError(f"grace_days must be between 0 and {MAX_GRACE_DAYS}")
    stamp = format_instant(now_utc())
    with store.transaction():
        clash = store.one("SELECT id FROM membership_plans WHERE name = ?", (cleaned,))
        if clash is not None:
            raise ConflictError(
                f"a membership plan named {cleaned!r} already exists",
                details={"plan_id": int(clash["id"])},
            )
        cursor = store.execute(
            "INSERT INTO membership_plans (name, price_cents, period_days,"
            " included_wheel_minutes, included_firing_units, max_freeze_days,"
            " grace_days, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (
                cleaned,
                price_cents,
                period_days,
                included_wheel_minutes,
                included_firing_units,
                max_freeze_days,
                grace_days,
                stamp,
                stamp,
            ),
        )
        plan_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="plan.created",
            entity="membership_plan",
            entity_id=plan_id,
            detail={"name": cleaned, "price_cents": price_cents, "period_days": period_days},
        )
        return get_plan(store, plan_id)


def retire_plan(store: Store, plan_id: int, *, actor: str) -> MembershipPlan:
    """Retire a plan: blocks new sales, never touches sold periods."""
    actor = require_actor(actor)
    with store.transaction():
        plan = get_plan(store, plan_id)
        if plan.status == "retired":
            return plan
        store.execute(
            "UPDATE membership_plans SET status = 'retired', updated_at = ? WHERE id = ?",
            (format_instant(now_utc()), plan_id),
        )
        store.audit(actor=actor, action="plan.retired", entity="membership_plan", entity_id=plan_id)
        return get_plan(store, plan_id)


def list_plans(
    store: Store, *, status: str | None = None, limit: int | None = None, offset: int = 0
) -> list[MembershipPlan]:
    builder = ClauseBuilder().choice("status", status, PLAN_STATUSES)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM membership_plans{builder.where()} ORDER BY name COLLATE NOCASE, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [plan_from_row(row) for row in rows]
