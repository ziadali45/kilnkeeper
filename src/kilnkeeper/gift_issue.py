"""Gift card issuance: paid-now, comp and on-account channels.

Issuance is a liability, not revenue and not a billing payment:
paid-now tender is recorded on the card row, comp needs a reason,
and on-account raises a sourced ``gift_card`` charge against the
purchaser. The plaintext code is returned once; a request-id replay
returns the card without the code, which is not recoverable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.gift_cards import (
    DIRECT_ISSUE_METHODS,
    GiftCard,
    card_balance,
    code_hash,
    generate_code,
    get_card,
    record_gift_event,
)
from kilnkeeper.members import get_member
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

DEFAULT_EXPIRY_MONTHS = 24


@dataclass(frozen=True)
class IssuedCard:
    card: GiftCard
    code: str | None
    balance_cents: int

    def to_dict(self) -> dict[str, object]:
        payload = self.card.to_dict()
        payload["balance_cents"] = self.balance_cents
        payload["code"] = self.code
        if self.code is None:
            payload["code_note"] = "already issued; code not recoverable, replace if lost"
        return payload


def issue_gift_card(
    store: Store,
    *,
    amount_cents: int,
    actor: str,
    method: str = "cash",
    reference: str = "",
    purchaser_member_id: int | None = None,
    recipient_member_id: int | None = None,
    recipient_name: str = "",
    note: str = "",
    expires_at: datetime | None = None,
    request_id: str | None = None,
    now: datetime | None = None,
) -> IssuedCard:
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("a gift card must be issued for a positive amount")
    if method not in DIRECT_ISSUE_METHODS:
        raise ValidationError(
            f"method must be one of {DIRECT_ISSUE_METHODS}, got {method!r}; "
            "refund and replacement cards come from their own flows"
        )
    if method == "comp" and not note.strip():
        raise ValidationError("a comp gift card needs a reason in the note")
    if method == "on_account" and purchaser_member_id is None:
        raise ValidationError("on-account issuance needs a purchaser member")
    request = request_id.strip() if request_id is not None else None
    if request_id is not None and not request:
        raise ValidationError("request_id must not be blank")
    moment = now or now_utc()
    expiry = expires_at or (moment + timedelta(days=DEFAULT_EXPIRY_MONTHS * 30))
    if expiry <= moment:
        raise ValidationError("gift card expiry must be in the future")
    with store.transaction():
        if request is not None:
            prior = store.one("SELECT id FROM gift_cards WHERE request_id = ?", (request,))
            if prior is not None:
                card = get_card(store, int(prior["id"]))
                if (
                    card.face_cents != amount_cents
                    or card.issue_method != method
                    or card.purchaser_member_id != purchaser_member_id
                    or card.recipient_member_id != recipient_member_id
                ):
                    raise ConflictError(
                        "request_id was already used for a different gift card",
                        details={"request_id": request, "gift_card_id": card.id},
                    )
                return IssuedCard(card, None, card_balance(store, card.id))
        if purchaser_member_id is not None:
            purchaser = get_member(store, purchaser_member_id)
            if purchaser.status == "left" and method != "comp":
                raise ConflictError("a member who has left cannot buy gift cards")
        if recipient_member_id is not None:
            recipient = get_member(store, recipient_member_id)
            if recipient.status == "left":
                raise ConflictError("a member who has left cannot receive gift cards")
        code = generate_code()
        cursor = store.execute(
            "INSERT INTO gift_cards (code_hash, code_last4, face_cents,"
            " purchaser_member_id, recipient_member_id, recipient_name,"
            " issue_method, issue_reference, request_id, issued_by, issued_at,"
            " expires_at, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                code_hash(code),
                code[-4:],
                amount_cents,
                purchaser_member_id,
                recipient_member_id,
                recipient_name.strip(),
                method,
                reference.strip(),
                request,
                actor,
                format_instant(moment),
                format_instant(expiry),
                note.strip(),
            ),
        )
        card_id = int(cursor.lastrowid or 0)
        record_gift_event(
            store,
            card_id,
            kind="issue",
            amount_cents=amount_cents,
            actor=actor,
            note=note,
            source_type="gift_card_issue",
            source_id=card_id,
            now=moment,
        )
        if method == "on_account":
            assert purchaser_member_id is not None
            charge = create_charge(
                store,
                member_id=purchaser_member_id,
                kind="gift_card",
                amount_cents=amount_cents,
                description=f"Gift card issued (••••{code[-4:]})",
                actor=actor,
                source_type="gift_card",
                source_id=card_id,
            )
            store.execute(
                "UPDATE gift_cards SET issue_charge_id = ? WHERE id = ?",
                (charge.id, card_id),
            )
        store.audit(
            actor=actor,
            action="gift_card.issued",
            entity="gift_card",
            entity_id=card_id,
            detail={
                "amount_cents": amount_cents,
                "method": method,
                "code_last4": code[-4:],
            },
        )
        return IssuedCard(get_card(store, card_id), code, amount_cents)
