"""Payment plans: schedule money already owed, allocate real payments.

A plan never creates principal; the ledger stays the source of truth.
The only new money is a late fee, charged through billing as a sourced
idempotent charge. Payments made through the plan allocate oldest
first; ordinary ledger payments do not allocate (documented behaviour,
so the desk uses ``payment-plan pay`` for plan money).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from kilnkeeper.billing import create_charge, member_balance_cents, record_payment
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.members import get_member
from kilnkeeper.money import apply_percent
from kilnkeeper.payment_plan_model import (
    INTERVALS,
    Instalment,
    PaymentPlan,
    get_instalment,
    get_plan,
    list_plans,
    live_plan_for_member,
    plan_instalments,
    plan_summary,
    schedule_amounts,
    schedule_dates,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_date


def _validate_terms(
    *,
    instalment_count: int,
    interval: str,
    first_due_on: str,
    grace_days: int,
    late_fee_percent: int,
    late_fee_cap_cents: int | None,
    default_after_missed: int,
    today: date,
) -> date:
    if isinstance(instalment_count, bool) or not 2 <= instalment_count <= 24:
        raise ValidationError("instalment count must be between 2 and 24")
    if interval not in INTERVALS:
        raise ValidationError(f"interval must be one of {INTERVALS}")
    first_due = date.fromisoformat(parse_date(first_due_on, field="first_due_on"))
    if not today <= first_due <= today + timedelta(days=366):
        raise ValidationError("first due date must be within the next year")
    if not 0 <= grace_days <= 30:
        raise ValidationError("grace days must be between 0 and 30")
    if not 0 <= late_fee_percent <= 25:
        raise ValidationError("late fee percent must be between 0 and 25")
    if late_fee_cap_cents is not None and late_fee_cap_cents <= 0:
        raise ValidationError("late fee cap must be positive")
    if late_fee_percent == 0 and late_fee_cap_cents is not None:
        raise ValidationError("a late fee cap needs a late fee percent")
    if not 1 <= default_after_missed <= 12:
        raise ValidationError("default threshold must be between 1 and 12")
    return first_due


def _refresh_plan_state(store: Store, plan_id: int, actor: str, now: datetime) -> None:
    plan = get_plan(store, plan_id)
    live = [i for i in plan_instalments(store, plan_id) if i.cancelled_at is None]
    stamp = format_instant(now)
    for instalment in live:
        if instalment.outstanding_cents == 0:
            store.execute(
                "UPDATE payment_plan_instalments SET settled_at ="
                " COALESCE(settled_at, ?), updated_at = ? WHERE id = ?",
                (stamp, stamp, instalment.id),
            )
    if live and all(i.outstanding_cents == 0 for i in live):
        if plan.status in ("active", "defaulted"):
            store.execute(
                "UPDATE payment_plans SET status = 'completed', completed_at = ?,"
                " updated_at = ? WHERE id = ?",
                (stamp, stamp, plan_id),
            )
            store.audit(
                actor=actor,
                action="payment_plan.completed",
                entity="payment_plan",
                entity_id=plan_id,
                detail={},
            )
    elif plan.status == "defaulted":
        missed = sum(1 for i in live if i.status(now.date()) == "overdue")
        if missed == 0:
            store.execute(
                "UPDATE payment_plans SET status = 'active', defaulted_at = NULL,"
                " updated_at = ? WHERE id = ?",
                (stamp, plan_id),
            )
            store.audit(
                actor=actor,
                action="payment_plan.cured",
                entity="payment_plan",
                entity_id=plan_id,
                detail={},
            )


def _allocate(
    store: Store,
    plan_id: int,
    payment_id: int,
    amount_cents: int,
    actor: str,
    now: datetime,
) -> list[dict[str, object]]:
    """Allocate oldest first; excess stays unallocated on the ledger."""
    remaining = amount_cents
    allocations: list[dict[str, object]] = []
    stamp = format_instant(now)
    for instalment in plan_instalments(store, plan_id):
        if remaining <= 0:
            break
        if instalment.cancelled_at is not None or instalment.outstanding_cents == 0:
            continue
        applied = min(remaining, instalment.outstanding_cents)
        store.execute(
            "INSERT OR IGNORE INTO payment_plan_allocations (plan_id,"
            " instalment_id, payment_id, amount_cents, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (plan_id, instalment.id, payment_id, applied, actor, stamp),
        )
        allocations.append(
            {"instalment_id": instalment.id, "seq": instalment.seq, "amount_cents": applied}
        )
        remaining -= applied
    if allocations:
        store.audit(
            actor=actor,
            action="payment_plan.allocated",
            entity="payment_plan",
            entity_id=plan_id,
            detail={
                "payment_id": payment_id,
                "allocated_cents": amount_cents - remaining,
                "instalment_ids": [a["instalment_id"] for a in allocations],
            },
        )
    _refresh_plan_state(store, plan_id, actor, now)
    return allocations


@dataclass(frozen=True)
class NewPlan:
    member_id: int
    total_cents: int
    down_payment_cents: int
    down_payment_method: str
    instalment_count: int
    interval: str
    first_due: date
    grace_days: int
    late_fee_percent: int
    late_fee_cap_cents: int | None
    default_after_missed: int
    supersedes_plan_id: int | None
    actor: str
    now: datetime


def _insert_plan(store: Store, new: NewPlan) -> PaymentPlan:
    stamp = format_instant(new.now)
    cursor = store.execute(
        "INSERT INTO payment_plans (member_id, total_cents, down_payment_cents,"
        " instalment_count, interval, first_due_on, grace_days, late_fee_percent,"
        " late_fee_cap_cents, default_after_missed, supersedes_plan_id,"
        " created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?,"
        " ?, ?, ?, ?, ?)",
        (
            new.member_id,
            new.total_cents,
            new.down_payment_cents,
            new.instalment_count,
            new.interval,
            new.first_due.isoformat(),
            new.grace_days,
            new.late_fee_percent,
            new.late_fee_cap_cents,
            new.default_after_missed,
            new.supersedes_plan_id,
            new.actor,
            stamp,
            stamp,
        ),
    )
    plan_id = int(cursor.lastrowid or 0)
    rows: list[tuple[int, str, str, int]] = []
    if new.down_payment_cents > 0:
        rows.append((0, "down_payment", new.now.date().isoformat(), new.down_payment_cents))
    financed = new.total_cents - new.down_payment_cents
    amounts = schedule_amounts(financed, new.instalment_count)
    dates = schedule_dates(new.first_due, new.instalment_count, new.interval)
    rows += [
        (seq, "instalment", due.isoformat(), amount)
        for seq, (due, amount) in enumerate(zip(dates, amounts, strict=True), 1)
    ]
    for seq, kind, due_on, amount in rows:
        store.execute(
            "INSERT INTO payment_plan_instalments (plan_id, seq, kind, due_on,"
            " amount_cents, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (plan_id, seq, kind, due_on, amount, stamp, stamp),
        )
    if new.down_payment_cents > 0:
        payment = record_payment(
            store,
            member_id=new.member_id,
            amount_cents=new.down_payment_cents,
            actor=new.actor,
            method=new.down_payment_method,
            source_type="payment_plan",
            source_id=plan_id,
        )
        _allocate(store, plan_id, payment.id, new.down_payment_cents, new.actor, new.now)
    store.audit(
        actor=new.actor,
        action="payment_plan.created",
        entity="payment_plan",
        entity_id=plan_id,
        detail={
            "member_id": new.member_id,
            "total_cents": new.total_cents,
            "instalment_count": new.instalment_count,
            "interval": new.interval,
        },
    )
    return get_plan(store, plan_id)


def _check_plan_amount(
    store: Store,
    member_id: int,
    amount_cents: int | None,
    down_payment_cents: int,
    instalment_count: int,
) -> int:
    """Resolve and validate the plan total against the ledger balance."""
    get_member(store, member_id)
    balance = member_balance_cents(store, member_id)
    total = balance if amount_cents is None else amount_cents
    if balance <= 0:
        raise ConflictError("member has no outstanding balance", details={"balance_cents": balance})
    if total > balance:
        raise ConflictError(
            "plan amount exceeds the outstanding balance",
            details={"balance_cents": balance, "amount_cents": total},
        )
    if down_payment_cents >= total:
        raise ValidationError("down payment covers the whole amount; record a payment instead")
    if total - down_payment_cents < instalment_count:
        raise ValidationError("financed amount is too small for the schedule")
    existing = live_plan_for_member(store, member_id)
    if existing is not None:
        raise ConflictError(
            "member already has a live payment plan",
            details={"plan_id": existing.id},
        )
    return total


def create_plan(
    store: Store,
    *,
    member_id: int,
    instalment_count: int,
    interval: str,
    first_due_on: str,
    actor: str,
    amount_cents: int | None = None,
    down_payment_cents: int = 0,
    down_payment_method: str = "cash",
    grace_days: int = 3,
    late_fee_percent: int = 0,
    late_fee_cap_cents: int | None = None,
    default_after_missed: int = 2,
    now: datetime | None = None,
) -> PaymentPlan:
    actor = require_actor(actor)
    moment = now or now_utc()
    first_due = _validate_terms(
        instalment_count=instalment_count,
        interval=interval,
        first_due_on=first_due_on,
        grace_days=grace_days,
        late_fee_percent=late_fee_percent,
        late_fee_cap_cents=late_fee_cap_cents,
        default_after_missed=default_after_missed,
        today=moment.date(),
    )
    if down_payment_cents < 0:
        raise ValidationError("down payment must not be negative")
    if amount_cents is not None and amount_cents <= 0:
        raise ValidationError("plan amount must be positive")
    with store.transaction():
        total = _check_plan_amount(
            store, member_id, amount_cents, down_payment_cents, instalment_count
        )
        return _insert_plan(
            store,
            NewPlan(
                member_id=member_id,
                total_cents=total,
                down_payment_cents=down_payment_cents,
                down_payment_method=down_payment_method,
                instalment_count=instalment_count,
                interval=interval,
                first_due=first_due,
                grace_days=grace_days,
                late_fee_percent=late_fee_percent,
                late_fee_cap_cents=late_fee_cap_cents,
                default_after_missed=default_after_missed,
                supersedes_plan_id=None,
                actor=actor,
                now=moment,
            ),
        )


def pay_plan(
    store: Store,
    plan_id: int,
    *,
    amount_cents: int,
    actor: str,
    method: str = "cash",
    reference: str = "",
    now: datetime | None = None,
) -> dict[str, object]:
    """Record a payment and allocate it to the plan oldest first."""
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("payment amount must be positive")
    moment = now or now_utc()
    with store.transaction():
        plan = get_plan(store, plan_id)
        if plan.status not in ("active", "defaulted"):
            raise StateTransitionError(
                f"payment plan is {plan.status}", details={"status": plan.status}
            )
        payment = record_payment(
            store,
            member_id=plan.member_id,
            amount_cents=amount_cents,
            actor=actor,
            method=method,
            reference=reference,
            source_type="payment_plan",
            source_id=plan_id,
        )
        allocations = _allocate(store, plan_id, payment.id, amount_cents, actor, moment)
        return {
            "payment": payment.to_dict(),
            "allocations": allocations,
            "plan": plan_summary(store, plan_id, as_of=moment.date()),
        }


def _assess_late_fees(
    store: Store, plan: PaymentPlan, actor: str, now: datetime
) -> tuple[int, int]:
    """Charge each overdue instalment's fee once; never compound."""
    if plan.status != "active" or plan.late_fee_percent == 0:
        return 0, 0
    assessed = 0
    total = 0
    stamp = format_instant(now)
    for instalment in plan_instalments(store, plan.id):
        if instalment.status(now.date()) != "overdue":
            continue
        if instalment.late_fee_cents > 0:
            continue
        fee = min(
            apply_percent(instalment.amount_cents, plan.late_fee_percent),
            plan.late_fee_cap_cents or instalment.amount_cents,
            instalment.amount_cents,
        )
        if fee <= 0:
            continue
        charge = create_charge(
            store,
            member_id=plan.member_id,
            kind="late_fee",
            amount_cents=fee,
            description=(f"Late fee: payment plan {plan.id} instalment {instalment.seq}"),
            actor=actor,
            source_type="payment_plan_instalment",
            source_id=instalment.id,
        )
        store.execute(
            "UPDATE payment_plan_instalments SET late_fee_cents = ?,"
            " late_fee_charge_id = ?, late_fee_assessed_at = ?, updated_at = ?"
            " WHERE id = ?",
            (fee, charge.id, stamp, stamp, instalment.id),
        )
        assessed += 1
        total += fee
    return assessed, total


def sweep_payment_plans(
    store: Store, *, actor: str, now: datetime | None = None
) -> dict[str, object]:
    """Assess late fees, default missed plans, complete settled ones."""
    actor = require_actor(actor)
    moment = now or now_utc()
    fees = 0
    fee_total = 0
    defaulted: list[int] = []
    with store.transaction():
        live = [
            plan for status in ("active", "defaulted") for plan in list_plans(store, status=status)
        ]
        for plan in live:
            assessed, total = _assess_late_fees(store, plan, actor, moment)
            fees += assessed
            fee_total += total
            instalments = plan_instalments(store, plan.id)
            missed = sum(1 for i in instalments if i.status(moment.date()) == "overdue")
            if plan.status == "active" and missed >= plan.default_after_missed:
                stamp = format_instant(moment)
                store.execute(
                    "UPDATE payment_plans SET status = 'defaulted',"
                    " defaulted_at = ?, updated_at = ? WHERE id = ?",
                    (stamp, stamp, plan.id),
                )
                store.audit(
                    actor=actor,
                    action="payment_plan.defaulted",
                    entity="payment_plan",
                    entity_id=plan.id,
                    detail={"missed": missed},
                )
                defaulted.append(plan.id)
            _refresh_plan_state(store, plan.id, actor, moment)
        store.audit(
            actor=actor,
            action="payment_plan.swept",
            entity="payment_plan",
            entity_id=0,
            detail={
                "fees_assessed": fees,
                "fee_cents_total": fee_total,
                "defaulted_plan_ids": defaulted,
            },
        )
    return {"fees_assessed": fees, "fee_cents_total": fee_total, "defaulted_plan_ids": defaulted}


def cancel_plan(
    store: Store,
    plan_id: int,
    *,
    actor: str,
    reason: str,
    now: datetime | None = None,
) -> PaymentPlan:
    """Cancel the schedule; assessed fees remain owed on the ledger."""
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("cancelling a plan needs a reason")
    moment = now or now_utc()
    stamp = format_instant(moment)
    with store.transaction():
        plan = get_plan(store, plan_id)
        if plan.status not in ("active", "defaulted"):
            raise StateTransitionError(
                f"payment plan is {plan.status}", details={"status": plan.status}
            )
        for instalment in plan_instalments(store, plan_id):
            if instalment.outstanding_cents > 0 and instalment.cancelled_at is None:
                store.execute(
                    "UPDATE payment_plan_instalments SET cancelled_at = ?,"
                    " updated_at = ? WHERE id = ?",
                    (stamp, stamp, instalment.id),
                )
        store.execute(
            "UPDATE payment_plans SET status = 'cancelled', cancelled_at = ?,"
            " cancelled_by = ?, cancel_reason = ?, updated_at = ? WHERE id = ?",
            (stamp, actor, cleaned, stamp, plan_id),
        )
        store.audit(
            actor=actor,
            action="payment_plan.cancelled",
            entity="payment_plan",
            entity_id=plan_id,
            detail={"reason": cleaned},
        )
        return get_plan(store, plan_id)


def waive_late_fee(
    store: Store,
    instalment_id: int,
    *,
    actor: str,
    reason: str,
    now: datetime | None = None,
) -> Instalment:
    """Waive an assessed unpaid fee, voiding its charge in place."""
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("waiving a late fee needs a reason")
    moment = now or now_utc()
    stamp = format_instant(moment)
    with store.transaction():
        instalment = get_instalment(store, instalment_id)
        if instalment.late_fee_cents == 0 or instalment.late_fee_waived:
            raise StateTransitionError("instalment has no assessed late fee")
        if instalment.paid_cents > instalment.amount_cents:
            raise ConflictError("late fee already paid; refund via an adjustment instead")
        store.execute(
            "UPDATE charges SET voided_at = ?, voided_by = ?, void_reason = ?"
            " WHERE id = (SELECT late_fee_charge_id"
            " FROM payment_plan_instalments WHERE id = ?)",
            (stamp, actor, cleaned, instalment_id),
        )
        store.execute(
            "UPDATE payment_plan_instalments SET late_fee_waived_at = ?,"
            " late_fee_waived_by = ?, late_fee_waive_reason = ?, updated_at = ?"
            " WHERE id = ?",
            (stamp, actor, cleaned, stamp, instalment_id),
        )
        store.audit(
            actor=actor,
            action="payment_plan.late_fee_waived",
            entity="payment_plan",
            entity_id=instalment.plan_id,
            detail={"instalment_id": instalment_id, "reason": cleaned},
        )
        _refresh_plan_state(store, instalment.plan_id, actor, moment)
        return get_instalment(store, instalment_id)
