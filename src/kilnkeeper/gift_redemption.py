"""Gift redemption into member billing: the universal sink.

Redeeming posts a ``redeem`` ledger event and a sourced billing
payment with method ``gift_card`` in one transaction, so booking,
membership, class, firing, glaze and manual charges all settle with
no changes to those domains. Reversal voids the payment and posts
the offsetting event atomically; direct payment void is refused.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import Payment, get_payment, record_payment
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.gift_cards import (
    GiftCard,
    card_balance,
    effective_status,
    get_card,
    get_card_by_code,
    record_gift_event,
)
from kilnkeeper.members import get_member
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class Redemption:
    card: GiftCard
    payment: Payment
    amount_cents: int
    balance_cents: int

    def to_dict(self) -> dict[str, object]:
        return {
            "gift_card_id": self.card.id,
            "code_last4": self.card.code_last4,
            "payment_id": self.payment.id,
            "amount_cents": self.amount_cents,
            "balance_cents": self.balance_cents,
        }


def check_redeemable(store: Store, card: GiftCard, *, now: datetime) -> int:
    balance = card_balance(store, card.id)
    status = effective_status(card, balance, now=now)
    if status != "active":
        raise ConflictError(
            f"gift card is {status} and cannot be redeemed",
            details={"gift_card_id": card.id, "status": status},
        )
    return balance


def redeem_to_member(
    store: Store,
    *,
    code: str,
    member_id: int,
    amount_cents: int,
    actor: str,
    request_id: str | None = None,
    now: datetime | None = None,
) -> Redemption:
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("a redemption must be a positive amount")
    moment = now or now_utc()
    with store.transaction():
        get_member(store, member_id)
        card = get_card_by_code(store, code)
        if request_id is not None:
            prior = store.one(
                "SELECT * FROM gift_card_events WHERE gift_card_id = ? AND request_id = ?",
                (card.id, request_id.strip()),
            )
            if prior is not None:
                if int(prior["amount_cents"]) != -amount_cents or prior["payment_id"] is None:
                    raise ConflictError(
                        "request_id was already used for a different redemption",
                        details={"request_id": request_id},
                    )
                payment = get_payment(store, int(prior["payment_id"]))
                if payment.member_id != member_id:
                    raise ConflictError(
                        "request_id was already used for a different member",
                        details={"request_id": request_id},
                    )
                return Redemption(
                    get_card(store, card.id), payment, amount_cents, card_balance(store, card.id)
                )
        balance = check_redeemable(store, card, now=moment)
        if amount_cents > balance:
            raise ConflictError(
                "redemption exceeds the gift card balance",
                details={"balance_cents": balance, "amount_cents": amount_cents},
            )
        event = record_gift_event(
            store,
            card.id,
            kind="redeem",
            amount_cents=-amount_cents,
            actor=actor,
            request_id=request_id,
            now=moment,
        )
        payment = record_payment(
            store,
            member_id=member_id,
            amount_cents=amount_cents,
            actor=actor,
            method="gift_card",
            reference=f"gift card ••••{card.code_last4}",
            source_type="gift_card_event",
            source_id=event.id,
        )
        store.execute(
            "UPDATE gift_card_events SET payment_id = ? WHERE id = ?",
            (payment.id, event.id),
        )
        return Redemption(get_card(store, card.id), payment, amount_cents, balance - amount_cents)


def reverse_redemption(
    store: Store,
    payment_id: int,
    *,
    actor: str,
    reason: str,
    now: datetime | None = None,
    keep_cents: int = 0,
) -> Redemption:
    """Reverse a redemption, optionally keeping part as payment.

    ``keep_cents`` stays settled (e.g. a late-cancellation fee) by
    netting against the reversal instead of re-debiting the card, so
    a card frozen or expired since the original redemption cannot
    block the cancellation.
    """
    if keep_cents < 0:
        raise ValidationError("keep_cents must not be negative")
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("reversing a redemption needs a reason")
    moment = now or now_utc()
    with store.transaction():
        payment = get_payment(store, payment_id)
        if payment.method != "gift_card" or payment.source_type != "gift_card_event":
            raise ConflictError("that payment is not a gift card redemption")
        if payment.is_voided:
            raise ConflictError(f"payment {payment_id} is already voided")
        event_row = store.one(
            "SELECT gift_card_id FROM gift_card_events WHERE id = ?", (payment.source_id,)
        )
        if event_row is None:
            raise ConflictError("redemption event is missing")
        card_id = int(event_row["gift_card_id"])
        store.execute(
            "UPDATE payments SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
            (format_instant(moment), actor, reason.strip(), payment_id),
        )
        keep = min(keep_cents, payment.amount_cents)
        reversal_cents = payment.amount_cents - keep
        if reversal_cents > 0:
            record_gift_event(
                store,
                card_id,
                kind="reversal",
                amount_cents=reversal_cents,
                actor=actor,
                note=reason,
                source_type="gift_redemption_reversal",
                source_id=payment_id,
                payment_id=payment_id,
                now=moment,
            )
        if keep > 0:
            record_payment(
                store,
                member_id=payment.member_id,
                amount_cents=keep,
                actor=actor,
                method="gift_card",
                reference=f"gift card kept on reversal of payment {payment_id}",
                source_type="gift_redemption_reversal",
                source_id=payment_id,
            )
        store.audit(
            actor=actor,
            action="gift_card.redemption_reversed",
            entity="gift_card",
            entity_id=card_id,
            detail={"payment_id": payment_id, "amount_cents": payment.amount_cents},
        )
        card = get_card(store, card_id)
        return Redemption(
            card, get_payment(store, payment_id), payment.amount_cents, card_balance(store, card_id)
        )


def redeem_card_to_member(
    store: Store,
    *,
    card_id: int,
    member_id: int,
    amount_cents: int,
    actor: str,
    now: datetime | None = None,
) -> Redemption:
    """Redeem by card id for internal flows that already hold the card."""
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("a redemption must be a positive amount")
    moment = now or now_utc()
    with store.transaction():
        get_member(store, member_id)
        card = get_card(store, card_id)
        balance = check_redeemable(store, card, now=moment)
        if amount_cents > balance:
            raise ConflictError(
                "redemption exceeds the gift card balance",
                details={"balance_cents": balance, "amount_cents": amount_cents},
            )
        event = record_gift_event(
            store, card.id, kind="redeem", amount_cents=-amount_cents, actor=actor, now=moment
        )
        payment = record_payment(
            store,
            member_id=member_id,
            amount_cents=amount_cents,
            actor=actor,
            method="gift_card",
            reference=f"gift card ••••{card.code_last4}",
            source_type="gift_card_event",
            source_id=event.id,
        )
        store.execute(
            "UPDATE gift_card_events SET payment_id = ? WHERE id = ?", (payment.id, event.id)
        )
        return Redemption(get_card(store, card.id), payment, amount_cents, balance - amount_cents)
