"""Commission money: derived from billing charges and linked payments.

Billed is the sum of non-voided commission charges (deposit,
milestones, final, cancellation settlement, refund adjustment);
paid is the sum of non-voided linked payments. Nothing is stored,
so voiding a charge or payment in billing corrects this view.
"""

from __future__ import annotations

from dataclasses import dataclass

from kilnkeeper.billing import Payment, create_charge, get_payment, record_payment
from kilnkeeper.commissions import get_commission
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class CommissionMoney:
    total_price_cents: int
    deposit_due_cents: int
    deposit_paid_cents: int
    billed_cents: int
    paid_cents: int
    refund_due_unpaid_cents: int

    @property
    def balance_due_cents(self) -> int:
        return self.billed_cents - self.paid_cents

    @property
    def unbilled_cents(self) -> int:
        return self.total_price_cents - self.billed_cents

    def to_dict(self) -> dict[str, object]:
        return {
            "total_price_cents": self.total_price_cents,
            "deposit_due_cents": self.deposit_due_cents,
            "deposit_paid_cents": self.deposit_paid_cents,
            "billed_cents": self.billed_cents,
            "paid_cents": self.paid_cents,
            "balance_due_cents": self.balance_due_cents,
            "unbilled_cents": self.unbilled_cents,
            "refund_due_unpaid_cents": self.refund_due_unpaid_cents,
        }


def _sum(store: Store, sql: str, params: tuple[object, ...]) -> int:
    row = store.one(sql, params)
    return int(row["total"]) if row is not None and row["total"] is not None else 0


def commission_money(store: Store, commission_id: int) -> CommissionMoney:
    commission = get_commission(store, commission_id)
    billed = _sum(
        store,
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM charges"
        " WHERE voided_at IS NULL AND kind IN ('commission', 'adjustment')"
        " AND ((source_type = 'commission' AND source_id = ?)"
        "   OR (source_type = 'commission_final' AND source_id = ?)"
        "   OR (source_type = 'commission_cancellation' AND source_id = ?)"
        "   OR (source_type = 'commission_refund_payout' AND source_id = ?)"
        "   OR id IN (SELECT charge_id FROM commission_milestones"
        "             WHERE commission_id = ? AND charge_id IS NOT NULL)"
        "   OR id IN (SELECT adjustment_charge_id FROM commission_refunds"
        "             WHERE commission_id = ?"
        "             AND adjustment_charge_id IS NOT NULL))",
        (commission_id,) * 6,
    )
    paid = _sum(
        store,
        "SELECT COALESCE(SUM(p.amount_cents), 0) AS total"
        " FROM commission_payment_links l JOIN payments p ON p.id = l.payment_id"
        " WHERE l.commission_id = ? AND p.voided_at IS NULL",
        (commission_id,),
    )
    deposit_paid = _sum(
        store,
        "SELECT COALESCE(SUM(p.amount_cents), 0) AS total"
        " FROM commission_payment_links l JOIN payments p ON p.id = l.payment_id"
        " WHERE l.commission_id = ? AND l.role = 'deposit' AND p.voided_at IS NULL",
        (commission_id,),
    )
    refund_unpaid = _sum(
        store,
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM commission_refunds"
        " WHERE commission_id = ? AND paid_out_at IS NULL",
        (commission_id,),
    )
    return CommissionMoney(
        total_price_cents=commission.total_price_cents,
        deposit_due_cents=commission.deposit_due_cents,
        deposit_paid_cents=min(deposit_paid, commission.deposit_due_cents),
        billed_cents=billed,
        paid_cents=paid,
        refund_due_unpaid_cents=refund_unpaid,
    )


def pay_commission(
    store: Store,
    commission_id: int,
    *,
    amount_cents: int,
    actor: str,
    method: str = "cash",
    reference: str = "",
    role: str | None = None,
    request_id: str | None = None,
) -> Payment:
    """Record a client payment linked to the commission. Role is
    derived: deposit until the deposit is covered, then installment,
    final when it settles the total."""
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("a payment must be greater than zero")
    if role is not None and role not in ("deposit", "installment", "final", "other"):
        raise ValidationError(f"unknown payment role: {role!r}")
    request = request_id.strip() if request_id is not None else None
    if request_id is not None and not request:
        raise ValidationError("request_id must not be blank")
    with store.transaction():
        if request is not None:
            prior = store.one(
                "SELECT commission_id, payment_id FROM commission_payment_links"
                " WHERE request_id = ?",
                (request,),
            )
            if prior is not None:
                payment = get_payment(store, int(prior["payment_id"]))
                if (
                    int(prior["commission_id"]) != commission_id
                    or payment.amount_cents != amount_cents
                    or payment.method != method
                ):
                    raise ConflictError(
                        "request_id was already used for a different payment",
                        details={"request_id": request},
                    )
                return payment
        commission = get_commission(store, commission_id)
        if commission.status in ("quoted", "cancelled"):
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " payments need an accepted commission",
                details={"commission_id": commission_id, "status": commission.status},
            )
        money = commission_money(store, commission_id)
        if money.paid_cents + amount_cents > commission.total_price_cents:
            raise ConflictError(
                "payment would exceed the commission total",
                details={
                    "commission_id": commission_id,
                    "paid_cents": money.paid_cents,
                    "total_price_cents": commission.total_price_cents,
                },
            )
        if money.deposit_paid_cents < commission.deposit_due_cents:
            derived = "deposit"
        elif money.paid_cents + amount_cents >= commission.total_price_cents:
            derived = "final"
        else:
            derived = "installment"
        if role is not None and role != derived:
            raise ValidationError(f"payment role is derived as {derived!r} here, got {role!r}")
        role = derived
        payment = record_payment(
            store,
            member_id=commission.client_member_id,
            amount_cents=amount_cents,
            actor=actor,
            method=method,
            reference=reference,
        )
        store.execute(
            "INSERT INTO commission_payment_links (commission_id, payment_id, role,"
            " linked_by, linked_at, request_id) VALUES (?, ?, ?, ?, ?, ?)",
            (commission_id, payment.id, role, actor, format_instant(now_utc()), request),
        )
        store.audit(
            actor=actor,
            action="commission.payment",
            entity="commission",
            entity_id=commission_id,
            detail={"payment_id": payment.id, "amount_cents": amount_cents, "role": role},
        )
        return payment


def pay_refund(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    method: str = "cash",
    reference: str = "",
) -> dict[str, object]:
    """Record the actual cash-out of a cancellation refund, once."""
    actor = require_actor(actor)
    if method not in ("cash", "card", "transfer", "other"):
        raise ValidationError(f"unknown refund method: {method!r}")
    with store.transaction():
        commission = get_commission(store, commission_id)
        row = store.one(
            "SELECT * FROM commission_refunds WHERE commission_id = ?", (commission_id,)
        )
        if row is None:
            raise ConflictError(
                f"commission {commission_id} has no refund due",
                details={"commission_id": commission_id},
            )
        if row["paid_out_at"] is not None:
            raise ConflictError(
                f"commission {commission_id} refund was already paid out",
                details={"commission_id": commission_id},
            )
        stamp = format_instant(now_utc())
        # Cash-out offsets the credit the settlement created, so the
        # member does not keep both the money and the account credit.
        create_charge(
            store,
            member_id=commission.client_member_id,
            kind="adjustment",
            amount_cents=int(row["amount_cents"]),
            description=f"Commission refund paid out: {commission.title}",
            actor=actor,
            source_type="commission_refund_payout",
            source_id=commission_id,
        )
        store.execute(
            "UPDATE commission_refunds SET paid_out_at = ?, paid_out_method = ?,"
            " paid_out_reference = ? WHERE id = ?",
            (stamp, method, reference.strip(), int(row["id"])),
        )
        store.audit(
            actor=actor,
            action="commission.refund_paid",
            entity="commission",
            entity_id=commission_id,
            detail={"amount_cents": int(row["amount_cents"]), "method": method},
        )
        return {
            "commission_id": commission_id,
            "amount_cents": int(row["amount_cents"]),
            "paid_out_at": stamp,
            "paid_out_method": method,
        }
