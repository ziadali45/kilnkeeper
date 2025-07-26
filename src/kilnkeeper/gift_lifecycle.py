"""Gift card lifecycle: freeze, void, reload, replace, expiry.

Freeze blocks redemption but not reversal credits. Voiding zeroes
the balance with a ``void`` event. Replacement issues a new card for
the current balance with the same expiry and zeroes the old one, so
value is conserved and the old code dies.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.gift_cards import (
    GiftCard,
    card_balance,
    card_balances,
    code_hash,
    generate_code,
    get_card,
    record_gift_event,
)
from kilnkeeper.gift_issue import IssuedCard
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant


def _set_status(
    store: Store, card: GiftCard, status: str, *, actor: str, moment: datetime, reason: str = ""
) -> GiftCard:
    stamp = format_instant(moment)
    store.execute(
        "UPDATE gift_cards SET status = ?,"
        " frozen_at = CASE WHEN ? = 'frozen' THEN ? ELSE frozen_at END,"
        " voided_at = CASE WHEN ? = 'voided' THEN ? ELSE voided_at END,"
        " void_reason = CASE WHEN ? = 'voided' THEN ? ELSE void_reason END"
        " WHERE id = ?",
        (status, status, stamp, status, stamp, status, reason, card.id),
    )
    store.audit(
        actor=actor,
        action=f"gift_card.{status}",
        entity="gift_card",
        entity_id=card.id,
        detail={"reason": reason, "code_last4": card.code_last4},
    )
    return get_card(store, card.id)


def freeze_card(store: Store, card_id: int, *, actor: str, reason: str = "") -> GiftCard:
    actor = require_actor(actor)
    with store.transaction():
        card = get_card(store, card_id)
        if card.status != "active":
            raise ConflictError(f"a {card.status} gift card cannot be frozen")
        return _set_status(store, card, "frozen", actor=actor, moment=now_utc(), reason=reason)


def unfreeze_card(store: Store, card_id: int, *, actor: str) -> GiftCard:
    actor = require_actor(actor)
    with store.transaction():
        card = get_card(store, card_id)
        if card.status != "frozen":
            raise ConflictError(f"a {card.status} gift card cannot be unfrozen")
        return _set_status(store, card, "active", actor=actor, moment=now_utc())


def void_card(store: Store, card_id: int, *, actor: str, reason: str) -> GiftCard:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("voiding a gift card needs a reason")
    moment = now_utc()
    with store.transaction():
        card = get_card(store, card_id)
        if card.status in ("voided", "replaced"):
            raise ConflictError(f"gift card {card_id} is already {card.status}")
        balance = card_balance(store, card_id)
        if balance > 0:
            record_gift_event(
                store,
                card_id,
                kind="void",
                amount_cents=-balance,
                actor=actor,
                note=reason,
                source_type="gift_card_void",
                source_id=card_id,
                now=moment,
            )
        if balance > 0 and card.issue_charge_id is not None and card.purchaser_member_id:
            # The issuance charge follows the card: credit back the
            # unredeemed remainder so the purchaser stops owing for
            # value that no longer exists.
            create_charge(
                store,
                member_id=card.purchaser_member_id,
                kind="adjustment",
                amount_cents=-balance,
                description=f"Gift card voided (••••{card.code_last4}): {reason.strip()}",
                actor=actor,
                source_type="gift_card_void",
                source_id=card_id,
            )
        return _set_status(store, card, "voided", actor=actor, moment=moment, reason=reason.strip())


def reload_card(
    store: Store,
    card_id: int,
    *,
    amount_cents: int,
    actor: str,
    extend_days: int = 0,
    note: str = "",
    request_id: str | None = None,
    now: datetime | None = None,
) -> GiftCard:
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("a reload must be a positive amount")
    if extend_days < 0:
        raise ValidationError("extend_days must not be negative")
    moment = now or now_utc()
    with store.transaction():
        card = get_card(store, card_id)
        if card.status != "active":
            raise ConflictError(f"a {card.status} gift card cannot be reloaded")
        if card.expires_at is not None and parse_instant(card.expires_at) <= moment:
            raise ConflictError("an expired gift card cannot be reloaded; extend it first")
        record_gift_event(
            store,
            card_id,
            kind="reload",
            amount_cents=amount_cents,
            actor=actor,
            note=note,
            request_id=request_id,
            now=moment,
        )
        if extend_days and card.expires_at is not None:
            expiry = parse_instant(card.expires_at) + timedelta(days=extend_days)
            store.execute(
                "UPDATE gift_cards SET expires_at = ? WHERE id = ?",
                (format_instant(expiry), card_id),
            )
        return get_card(store, card_id)


def replace_card(
    store: Store, card_id: int, *, actor: str, reason: str, now: datetime | None = None
) -> IssuedCard:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("replacing a gift card needs a reason")
    moment = now or now_utc()
    with store.transaction():
        card = get_card(store, card_id)
        if card.status in ("voided", "replaced"):
            raise ConflictError(f"a {card.status} gift card cannot be replaced")
        if card.expires_at is not None and parse_instant(card.expires_at) <= moment:
            raise ConflictError("an expired gift card cannot be replaced; extend it first")
        balance = card_balance(store, card_id)
        if balance <= 0:
            raise ConflictError("a depleted gift card has nothing to replace")
        code = generate_code()
        cursor = store.execute(
            "INSERT INTO gift_cards (code_hash, code_last4, face_cents,"
            " purchaser_member_id, recipient_member_id, recipient_name,"
            " issue_method, issue_reference, issued_by, issued_at, expires_at, note)"
            " VALUES (?, ?, ?, ?, ?, ?, 'replacement', ?, ?, ?, ?, ?)",
            (
                code_hash(code),
                code[-4:],
                balance,
                card.purchaser_member_id,
                card.recipient_member_id,
                card.recipient_name,
                f"replaces card {card.id}",
                actor,
                format_instant(moment),
                card.expires_at,
                reason.strip(),
            ),
        )
        new_id = int(cursor.lastrowid or 0)
        record_gift_event(
            store,
            new_id,
            kind="issue",
            amount_cents=balance,
            actor=actor,
            note=reason,
            source_type="gift_card_replacement",
            source_id=card_id,
            now=moment,
        )
        record_gift_event(
            store,
            card_id,
            kind="void",
            amount_cents=-balance,
            actor=actor,
            note=f"replaced: {reason.strip()}",
            source_type="gift_card_replaced",
            source_id=new_id,
            now=moment,
        )
        store.execute(
            "UPDATE gift_cards SET status = 'replaced', replaced_by_card_id = ? WHERE id = ?",
            (new_id, card_id),
        )
        if card.status == "frozen":
            # Replacement must not silently unfreeze a card frozen
            # for loss or fraud.
            store.execute(
                "UPDATE gift_cards SET status = 'frozen', frozen_at = ? WHERE id = ?",
                (format_instant(moment), new_id),
            )
        store.audit(
            actor=actor,
            action="gift_card.replaced",
            entity="gift_card",
            entity_id=card_id,
            detail={"replacement_id": new_id, "amount_cents": balance},
        )
        return IssuedCard(get_card(store, new_id), code, balance)


def expire_cards(store: Store, *, actor: str, now: datetime | None = None) -> list[GiftCard]:
    """Write off balances past expiry; idempotent per card."""
    actor = require_actor(actor)
    moment = now or now_utc()
    expired: list[GiftCard] = []
    with store.transaction():
        rows = store.all(
            "SELECT id FROM gift_cards WHERE status IN ('active', 'frozen')"
            " AND expires_at IS NOT NULL AND expires_at <= ? ORDER BY id",
            (format_instant(moment),),
        )
        balances = card_balances(store, [int(row["id"]) for row in rows])
        for row in rows:
            card_id = int(row["id"])
            balance = balances[card_id]
            if balance <= 0:
                continue
            record_gift_event(
                store,
                card_id,
                kind="expire",
                amount_cents=-balance,
                actor=actor,
                source_type="gift_expiry",
                source_id=card_id,
                now=moment,
            )
            expired.append(get_card(store, card_id))
    return expired


def extend_expiry(store: Store, card_id: int, *, actor: str, expires_at: datetime) -> GiftCard:
    actor = require_actor(actor)
    with store.transaction():
        card = get_card(store, card_id)
        if card.status in ("voided", "replaced"):
            raise ConflictError(f"a {card.status} gift card cannot be extended")
        if expires_at <= now_utc():
            raise ValidationError("new expiry must be in the future")
        if card.expires_at is not None and expires_at <= parse_instant(card.expires_at):
            raise ValidationError("extension must move expiry later, not shorten it")
        store.execute(
            "UPDATE gift_cards SET expires_at = ? WHERE id = ?",
            (format_instant(expires_at), card_id),
        )
        store.audit(
            actor=actor,
            action="gift_card.expiry_extended",
            entity="gift_card",
            entity_id=card_id,
            detail={"expires_at": format_instant(expires_at)},
        )
        return get_card(store, card_id)
