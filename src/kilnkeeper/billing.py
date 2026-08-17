"""Billing: charges, payments, balances and statements.

Money owed is a ledger, not a mutable balance column. A member's balance
is always derived — non-voided charges minus non-voided payments — so it
can never drift from the entries that explain it. Mistakes are voided
with a reason, never deleted or edited in place.

Charges raised by the system (a booking price, a cancellation fee, a
firing fee) carry a ``(source_type, source_id, kind)`` identity with a
unique index behind it. Raising the same charge twice — a retried command,
a re-run unload — returns the existing charge instead of double-charging
the member. Manual charges and signed adjustments have no source and are
always new entries.
"""

from __future__ import annotations

from kilnkeeper.billing_model import ALL_PAYMENT_METHODS as ALL_PAYMENT_METHODS  # re-export
from kilnkeeper.billing_model import CHARGE_KINDS as CHARGE_KINDS  # re-export
from kilnkeeper.billing_model import PAYMENT_METHODS as PAYMENT_METHODS  # re-export
from kilnkeeper.billing_model import Charge as Charge  # re-export
from kilnkeeper.billing_model import Payment as Payment  # re-export
from kilnkeeper.billing_model import _charge_from_row, _payment_from_row, _stamp
from kilnkeeper.billing_model import find_source_charge as find_source_charge  # re-export
from kilnkeeper.billing_model import get_charge as get_charge  # re-export
from kilnkeeper.billing_model import get_payment as get_payment  # re-export
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store

SOURCE_TYPES = (
    "booking",
    "class_clay_issue",
    "commission",
    "commission_cancellation",
    "commission_final",
    "commission_milestone",
    "commission_refund_payout",
    "enrolment",
    "enrolment_refund",
    "exhibition_entry",
    "exhibition_entry_refund",
    "exhibition_sale",
    "exhibition_sale_return",
    "gift_card",
    "gift_card_event",
    "gift_card_issue",
    "gift_card_replaced",
    "gift_card_replacement",
    "gift_card_void",
    "gift_expiry",
    "gift_redemption_reversal",
    "glaze_application",
    "glaze_batch",
    "goods_receipt_line",
    "kiln_load_item",
    "member",
    "membership_period",
    "payment_plan",
    "payment_plan_instalment",
    "piece",
    "shop_return",
    "shop_sale",
    "shop_sale_item",
    "shop_void",
    "storage_assignment",
    "storage_deposit",
    "storage_overdue",
    "storage_release",
    "storage_renewal",
    "tool_loan",
    "tool_loan_damage",
    "tool_loan_deposit",
    "tool_loan_deposit_refund",
    "tool_loan_lost",
    "tool_loan_lost_refund",
    "tool_loan_overdue",
    "tool_loan_return",
    "waitlist_entry",
)


def create_charge(
    store: Store,
    *,
    member_id: int,
    kind: str,
    amount_cents: int,
    description: str,
    actor: str,
    source_type: str | None = None,
    source_id: int | None = None,
) -> Charge:
    """Raise a charge; sourced charges are idempotent per source identity."""
    actor = require_actor(actor)
    if kind not in CHARGE_KINDS:
        raise ValidationError(f"kind must be one of {CHARGE_KINDS}, got {kind!r}")
    if amount_cents == 0:
        raise ValidationError("a charge of zero is not a charge; skip it instead")
    if kind != "adjustment" and amount_cents < 0:
        raise ValidationError("only adjustments may be negative")
    cleaned = description.strip()
    if not cleaned:
        raise ValidationError("a charge needs a description")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise ValidationError(f"unknown source_type {source_type!r}")
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValidationError("amount_cents must be an integer number of cents")
    if abs(amount_cents) > 100_000_000:
        raise ValidationError("amount_cents is implausibly large")
    with store.transaction():
        get_member(store, member_id)
        if source_type is not None and source_id is not None:
            existing = find_source_charge(
                store, source_type=source_type, source_id=source_id, kind=kind
            )
            if existing is not None:
                return existing
        cursor = store.execute(
            "INSERT INTO charges (member_id, kind, amount_cents, description,"
            " source_type, source_id, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                kind,
                amount_cents,
                cleaned,
                source_type,
                source_id,
                actor,
                _stamp(),
            ),
        )
        charge_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="charge.created",
            entity="charge",
            entity_id=charge_id,
            detail={"member_id": member_id, "kind": kind, "amount_cents": amount_cents},
        )
        return get_charge(store, charge_id)


def find_source_payment(
    store: Store, *, source_type: str, source_id: int, method: str
) -> Payment | None:
    row = store.one(
        "SELECT * FROM payments WHERE source_type = ? AND source_id = ? AND method = ?",
        (source_type, source_id, method),
    )
    return None if row is None else _payment_from_row(row)


def record_payment(
    store: Store,
    *,
    member_id: int,
    amount_cents: int,
    actor: str,
    method: str = "cash",
    reference: str = "",
    source_type: str | None = None,
    source_id: int | None = None,
) -> Payment:
    actor = require_actor(actor)
    if method not in ALL_PAYMENT_METHODS:
        raise ValidationError(f"method must be one of {ALL_PAYMENT_METHODS}, got {method!r}")
    if method == "gift_card" and source_type is None:
        raise ValidationError("gift_card payments must carry a source identity")
    if amount_cents <= 0:
        raise ValidationError("a payment must be greater than zero")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise ValidationError(f"unknown source_type {source_type!r}")
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValidationError("amount_cents must be an integer number of cents")
    if abs(amount_cents) > 100_000_000:
        raise ValidationError("amount_cents is implausibly large")
    with store.transaction():
        get_member(store, member_id)
        if source_type is not None and source_id is not None:
            existing = find_source_payment(
                store, source_type=source_type, source_id=source_id, method=method
            )
            if existing is not None:
                if existing.member_id != member_id or existing.amount_cents != amount_cents:
                    raise ConflictError(
                        "source payment already recorded with different terms",
                        details={"payment_id": existing.id},
                    )
                return existing
        cursor = store.execute(
            "INSERT INTO payments (member_id, amount_cents, method, reference,"
            " source_type, source_id, received_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                amount_cents,
                method,
                reference.strip(),
                source_type,
                source_id,
                actor,
                _stamp(),
            ),
        )
        payment_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="payment.recorded",
            entity="payment",
            entity_id=payment_id,
            detail={"member_id": member_id, "amount_cents": amount_cents, "method": method},
        )
        return get_payment(store, payment_id)


def void_charge(store: Store, charge_id: int, *, actor: str, reason: str) -> Charge:
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("voiding a charge needs a reason")
    with store.transaction():
        charge = get_charge(store, charge_id)
        if charge.is_voided:
            raise ConflictError(f"charge {charge_id} is already voided")
        if charge.source_type == "membership_period" and charge.kind == "membership":
            raise ConflictError(
                "cancel the membership period instead; voiding its charge "
                "would leave coverage live for free",
                details={"charge_id": charge_id, "source_id": charge.source_id},
            )
        if charge.source_type in ("exhibition_entry_refund", "exhibition_sale_return"):
            raise ConflictError(
                "a sourced refund adjustment cannot be voided; it would strand the refunded amount",
                details={"charge_id": charge_id, "source_type": charge.source_type},
            )
        if charge.kind == "gift_card":
            raise ConflictError(
                "void the gift card itself; its issuance charge follows the card",
                details={"charge_id": charge_id, "source_id": charge.source_id},
            )
        if charge.kind == "late_fee" and charge.source_type == "payment_plan_instalment":
            raise ConflictError(
                "waive the late fee on the payment plan instead",
                details={"charge_id": charge_id, "source_id": charge.source_id},
            )
        store.execute(
            "UPDATE charges SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
            (_stamp(), actor, cleaned, charge_id),
        )
        store.audit(
            actor=actor,
            action="charge.voided",
            entity="charge",
            entity_id=charge_id,
            detail={"reason": cleaned},
        )
        return get_charge(store, charge_id)


def void_payment(store: Store, payment_id: int, *, actor: str, reason: str) -> Payment:
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("voiding a payment needs a reason")
    with store.transaction():
        payment = get_payment(store, payment_id)
        if payment.is_voided:
            raise ConflictError(f"payment {payment_id} is already voided")
        if payment.method == "gift_card":
            raise ConflictError(
                "reverse the gift card redemption instead of voiding its payment",
                details={"payment_id": payment_id, "source_id": payment.source_id},
            )
        store.execute(
            "UPDATE payments SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
            (_stamp(), actor, cleaned, payment_id),
        )
        store.audit(
            actor=actor,
            action="payment.voided",
            entity="payment",
            entity_id=payment_id,
            detail={"reason": cleaned},
        )
        return get_payment(store, payment_id)


def member_balance_cents(store: Store, member_id: int) -> int:
    """What the member owes: non-voided charges minus non-voided payments."""
    get_member(store, member_id)
    charges = store.scalar(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM charges"
        " WHERE member_id = ? AND voided_at IS NULL",
        (member_id,),
    )
    payments = store.scalar(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
        " WHERE member_id = ? AND voided_at IS NULL",
        (member_id,),
    )
    charges_total = charges if isinstance(charges, int) else 0
    payments_total = payments if isinstance(payments, int) else 0
    return charges_total - payments_total


def list_charges(
    store: Store,
    *,
    member_id: int,
    include_voided: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[Charge]:
    get_member(store, member_id)
    builder = ClauseBuilder().eq("member_id", member_id)
    if not include_voided:
        builder.raw("voided_at IS NULL")
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM charges{builder.where()} ORDER BY created_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_charge_from_row(row) for row in rows]


def list_payments(
    store: Store,
    *,
    member_id: int,
    include_voided: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[Payment]:
    get_member(store, member_id)
    builder = ClauseBuilder().eq("member_id", member_id)
    if not include_voided:
        builder.raw("voided_at IS NULL")
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM payments{builder.where()} ORDER BY created_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_payment_from_row(row) for row in rows]
