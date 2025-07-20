from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.gift_cards import card_balance
from kilnkeeper.gift_issue import issue_gift_card
from kilnkeeper.gift_lifecycle import (
    expire_cards,
    extend_expiry,
    freeze_card,
    reload_card,
    replace_card,
    unfreeze_card,
    void_card,
)
from kilnkeeper.gift_redemption import redeem_card_to_member, redeem_to_member, reverse_redemption
from kilnkeeper.members import create_member
from kilnkeeper.store import Store

ACTOR = "desk"
NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _issue(store: Store, amount: int = 5000):  # type: ignore[no-untyped-def]
    return issue_gift_card(store, amount_cents=amount, actor=ACTOR, now=NOW)


def test_freeze_unfreeze_void(memory_store: Store) -> None:
    issued = _issue(memory_store)
    frozen = freeze_card(memory_store, issued.card.id, actor=ACTOR, reason="lost")
    assert frozen.status == "frozen"
    with pytest.raises(ConflictError):
        freeze_card(memory_store, issued.card.id, actor=ACTOR)
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    assert issued.code is not None
    with pytest.raises(ConflictError):
        redeem_to_member(
            memory_store, code=issued.code, member_id=member.id, amount_cents=100, actor=ACTOR
        )
    assert unfreeze_card(memory_store, issued.card.id, actor=ACTOR).status == "active"
    with pytest.raises(ConflictError):
        unfreeze_card(memory_store, issued.card.id, actor=ACTOR)
    with pytest.raises(ValidationError):
        void_card(memory_store, issued.card.id, actor=ACTOR, reason=" ")
    voided = void_card(memory_store, issued.card.id, actor=ACTOR, reason="fraud")
    assert voided.status == "voided"
    assert card_balance(memory_store, issued.card.id) == 0
    with pytest.raises(ConflictError):
        void_card(memory_store, issued.card.id, actor=ACTOR, reason="again")


def test_reload_replace_extend_expire(memory_store: Store) -> None:
    issued = _issue(memory_store)
    with pytest.raises(ValidationError):
        reload_card(memory_store, issued.card.id, amount_cents=0, actor=ACTOR, now=NOW)
    with pytest.raises(ValidationError):
        reload_card(
            memory_store, issued.card.id, amount_cents=100, actor=ACTOR, extend_days=-1, now=NOW
        )
    reloaded = reload_card(
        memory_store, issued.card.id, amount_cents=1000, actor=ACTOR, extend_days=30, now=NOW
    )
    assert card_balance(memory_store, reloaded.id) == 6000
    replacement = replace_card(memory_store, issued.card.id, actor=ACTOR, reason="lost", now=NOW)
    assert replacement.code is not None and replacement.code != issued.code
    assert card_balance(memory_store, replacement.card.id) == 6000
    assert card_balance(memory_store, issued.card.id) == 0
    with pytest.raises(ConflictError):
        reload_card(memory_store, issued.card.id, amount_cents=100, actor=ACTOR, now=NOW)
    extended = extend_expiry(
        memory_store, replacement.card.id, actor=ACTOR, expires_at=NOW + timedelta(days=800)
    )
    assert extended.expires_at is not None
    expired = expire_cards(memory_store, actor=ACTOR, now=NOW + timedelta(days=801))
    assert [card.id for card in expired] == [replacement.card.id]
    assert card_balance(memory_store, replacement.card.id) == 0
    assert expire_cards(memory_store, actor=ACTOR, now=NOW + timedelta(days=12)) == []
    with pytest.raises(ConflictError):
        extend_expiry(memory_store, issued.card.id, actor=ACTOR, expires_at=NOW)


def test_redeem_guards_and_reverse(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    issued = _issue(memory_store, 2000)
    assert issued.code is not None
    with pytest.raises(ValidationError):
        redeem_to_member(
            memory_store, code=issued.code, member_id=member.id, amount_cents=0, actor=ACTOR
        )
    with pytest.raises(ConflictError):
        redeem_to_member(
            memory_store, code=issued.code, member_id=member.id, amount_cents=2001, actor=ACTOR
        )
    with pytest.raises(ValidationError):
        redeem_card_to_member(
            memory_store, card_id=issued.card.id, member_id=member.id, amount_cents=0, actor=ACTOR
        )
    with pytest.raises(ConflictError):
        redeem_card_to_member(
            memory_store,
            card_id=issued.card.id,
            member_id=member.id,
            amount_cents=2001,
            actor=ACTOR,
        )
    redemption = redeem_card_to_member(
        memory_store, card_id=issued.card.id, member_id=member.id, amount_cents=2000, actor=ACTOR
    )
    assert redemption.balance_cents == 0
    with pytest.raises(ValidationError):
        reverse_redemption(memory_store, redemption.payment.id, actor=ACTOR, reason=" ")
    reversed_ = reverse_redemption(
        memory_store, redemption.payment.id, actor=ACTOR, reason="mistake"
    )
    assert reversed_.balance_cents == 2000
    with pytest.raises(ConflictError):
        reverse_redemption(memory_store, redemption.payment.id, actor=ACTOR, reason="again")


def test_issue_replay_returns_no_code(memory_store: Store) -> None:
    first = issue_gift_card(
        memory_store, amount_cents=1000, actor=ACTOR, now=NOW, request_id="req-1"
    )
    replay = issue_gift_card(
        memory_store, amount_cents=1000, actor=ACTOR, now=NOW, request_id="req-1"
    )
    assert replay.card.id == first.card.id
    assert replay.code is None


def test_issue_validation(memory_store: Store) -> None:
    from datetime import timedelta

    from kilnkeeper.errors import ValidationError

    cases = [
        {"amount_cents": 0},
        {"amount_cents": 100, "method": "bogus"},
        {"amount_cents": 100, "method": "comp"},
        {"amount_cents": 100, "method": "on_account"},
        {"amount_cents": 100, "request_id": "  "},
        {"amount_cents": 100, "expires_at": NOW - timedelta(days=1)},
    ]
    for kwargs in cases:
        with pytest.raises(ValidationError):
            issue_gift_card(memory_store, actor=ACTOR, now=NOW, **kwargs)  # type: ignore[arg-type]
    comp = issue_gift_card(
        memory_store, amount_cents=100, actor=ACTOR, now=NOW, method="comp", note="goodwill"
    )
    assert comp.balance_cents == 100
    assert comp.to_dict()["code"] == comp.code


def test_reversal_routes_to_replacement_head(memory_store: Store) -> None:
    from kilnkeeper.gift_cards import outstanding_liability_cents, record_gift_event

    issued = _issue(memory_store, 5000)
    record_gift_event(
        memory_store, issued.card.id, kind="redeem", amount_cents=-1000, actor=ACTOR, now=NOW
    )
    replacement = replace_card(memory_store, issued.card.id, actor=ACTOR, reason="lost", now=NOW)
    assert replacement.balance_cents == 4000
    event = record_gift_event(
        memory_store, issued.card.id, kind="reversal", amount_cents=1000, actor=ACTOR, now=NOW
    )
    assert event.gift_card_id == replacement.card.id
    assert card_balance(memory_store, issued.card.id) == 0
    assert card_balance(memory_store, replacement.card.id) == 5000
    assert outstanding_liability_cents(memory_store) == 5000


def test_reversal_onto_voided_card_refused(memory_store: Store) -> None:
    from kilnkeeper.gift_cards import record_gift_event

    issued = _issue(memory_store, 5000)
    record_gift_event(
        memory_store, issued.card.id, kind="redeem", amount_cents=-2000, actor=ACTOR, now=NOW
    )
    void_card(memory_store, issued.card.id, actor=ACTOR, reason="fraud")
    with pytest.raises(ConflictError, match="voided"):
        record_gift_event(
            memory_store, issued.card.id, kind="reversal", amount_cents=2000, actor=ACTOR, now=NOW
        )
    assert card_balance(memory_store, issued.card.id) == 0


def test_void_on_account_card_credits_purchaser(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents

    buyer = create_member(memory_store, name="Buyer", email="buyer@example.com", actor=ACTOR)
    issued = issue_gift_card(
        memory_store,
        amount_cents=5000,
        actor=ACTOR,
        now=NOW,
        method="on_account",
        purchaser_member_id=buyer.id,
    )
    assert member_balance_cents(memory_store, buyer.id) == 5000
    redeem_to_member(
        memory_store, code=issued.code, member_id=buyer.id, amount_cents=2000, actor=ACTOR, now=NOW
    )
    assert member_balance_cents(memory_store, buyer.id) == 3000
    void_card(memory_store, issued.card.id, actor=ACTOR, reason="issued in error")
    # Unredeemed 3000 credited back; redeemed 2000 stays settled.
    assert member_balance_cents(memory_store, buyer.id) == 0


def test_replace_expired_refused_and_frozen_stays_frozen(memory_store: Store) -> None:
    expired = issue_gift_card(
        memory_store, amount_cents=1000, actor=ACTOR, now=NOW, expires_at=NOW + timedelta(days=1)
    )
    with pytest.raises(ConflictError, match="expired"):
        replace_card(
            memory_store, expired.card.id, actor=ACTOR, reason="lost", now=NOW + timedelta(days=2)
        )
    issued = _issue(memory_store)
    freeze_card(memory_store, issued.card.id, actor=ACTOR, reason="lost")
    replacement = replace_card(memory_store, issued.card.id, actor=ACTOR, reason="lost", now=NOW)
    assert replacement.card.status == "frozen"


def test_extend_expiry_must_extend(memory_store: Store) -> None:
    issued = _issue(memory_store)
    assert issued.card.expires_at is not None
    with pytest.raises(ValidationError, match="later"):
        extend_expiry(
            memory_store, issued.card.id, actor=ACTOR, expires_at=NOW + timedelta(days=30)
        )


def test_reload_and_redeem_request_id_replay(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    issued = _issue(memory_store, 5000)
    reload_card(
        memory_store,
        issued.card.id,
        amount_cents=1000,
        actor=ACTOR,
        request_id="reload-1",
        now=NOW,
    )
    reload_card(
        memory_store,
        issued.card.id,
        amount_cents=1000,
        actor=ACTOR,
        request_id="reload-1",
        now=NOW,
    )
    assert card_balance(memory_store, issued.card.id) == 6000
    with pytest.raises(ConflictError, match="different gift card event"):
        reload_card(
            memory_store,
            issued.card.id,
            amount_cents=500,
            actor=ACTOR,
            request_id="reload-1",
            now=NOW,
        )
    first = redeem_to_member(
        memory_store,
        code=issued.code,
        member_id=member.id,
        amount_cents=2000,
        actor=ACTOR,
        request_id="redeem-1",
        now=NOW,
    )
    replay = redeem_to_member(
        memory_store,
        code=issued.code,
        member_id=member.id,
        amount_cents=2000,
        actor=ACTOR,
        request_id="redeem-1",
        now=NOW,
    )
    assert replay.payment.id == first.payment.id
    assert card_balance(memory_store, issued.card.id) == 4000
