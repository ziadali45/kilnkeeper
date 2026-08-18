"""Payment plan sweep, cancellation and late-fee waiver."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.money import apply_percent
from kilnkeeper.payment_plan_model import (
    Instalment,
    PaymentPlan,
    get_instalment,
    get_plan,
    list_plans,
    plan_instalments,
)
from kilnkeeper.payment_plans import refresh_plan_state
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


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
        if instalment.status(now.date()) != "overdue" or instalment.late_fee_cents > 0:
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
            description=f"Late fee: payment plan {plan.id} instalment {instalment.seq}",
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
            missed = sum(
                1 for i in plan_instalments(store, plan.id) if i.status(moment.date()) == "overdue"
            )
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
            refresh_plan_state(store, plan.id, actor, moment)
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
        refresh_plan_state(store, instalment.plan_id, actor, moment)
        return get_instalment(store, instalment_id)
