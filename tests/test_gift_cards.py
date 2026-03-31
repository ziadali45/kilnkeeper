from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import NotFoundError
from kilnkeeper.gift_cards import (
    GiftCard,
    code_hash,
    effective_status,
    generate_code,
    normalise_code,
)
from kilnkeeper.store import Store

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _card(status: str = "active", expires_at: str | None = None) -> GiftCard:
    return GiftCard(
        id=1,
        code_last4="ABCD",
        status=status,
        face_cents=5000,
        purchaser_member_id=None,
        recipient_member_id=None,
        recipient_name="",
        issue_method="cash",
        issue_reference="",
        issue_charge_id=None,
        issued_by="desk",
        issued_at="2027-01-01T00:00:00Z",
        expires_at=expires_at,
        replaced_by_card_id=None,
        note="",
    )


def test_code_format_check_char_and_hash() -> None:
    code = generate_code()
    assert re.fullmatch(r"[2-9A-Z]{4}(-[2-9A-Z]{4}){3}", code)
    assert normalise_code(code.lower().replace("-", " ")) == code.replace("-", "")
    assert len(code_hash(code)) == 64
    assert code.replace("-", "") not in code_hash(code)
    broken = code[:-1] + ("2" if code[-1] != "2" else "3")
    with pytest.raises(NotFoundError):
        normalise_code(broken)
    with pytest.raises(NotFoundError):
        normalise_code("not-a-code")


def test_effective_status_is_derived() -> None:
    assert effective_status(_card(), 100, now=NOW) == "active"
    assert effective_status(_card(), 0, now=NOW) == "depleted"
    expired = (NOW - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    assert effective_status(_card(expires_at=expired), 100, now=NOW) == "expired"
    assert effective_status(_card(status="frozen"), 0, now=NOW) == "frozen"


def test_ledger_balance_and_sourced_replay(memory_store) -> None:  # type: ignore[no-untyped-def]
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.gift_cards import card_balance, record_gift_event

    memory_store.execute(
        "INSERT INTO gift_cards (code_hash, code_last4, face_cents, issue_method,"
        " issued_by, issued_at) VALUES ('x', 'ABCD', 5000, 'cash', 'desk',"
        " '2027-01-01T00:00:00Z')"
    )
    record_gift_event(memory_store, 1, kind="issue", amount_cents=5000, actor="desk")
    spent = record_gift_event(
        memory_store,
        1,
        kind="redeem",
        amount_cents=-2000,
        actor="desk",
        source_type="shop_sale",
        source_id=9,
    )
    again = record_gift_event(
        memory_store,
        1,
        kind="redeem",
        amount_cents=-2000,
        actor="desk",
        source_type="shop_sale",
        source_id=9,
    )
    assert again.id == spent.id
    assert card_balance(memory_store, 1) == 3000
    with pytest.raises(ConflictError):
        record_gift_event(memory_store, 1, kind="redeem", amount_cents=-3001, actor="desk")


def test_issue_paid_comp_on_account_and_replay(memory_store) -> None:  # type: ignore[no-untyped-def]
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.gift_cards import get_card_by_code
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.members import create_member

    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor="desk")
    issued = issue_gift_card(
        memory_store, amount_cents=5000, actor="desk", method="card", request_id="gc-1"
    )
    assert issued.code is not None
    assert get_card_by_code(memory_store, issued.code).id == issued.card.id
    assert member_balance_cents(memory_store, ada.id) == 0
    replay = issue_gift_card(
        memory_store, amount_cents=5000, actor="desk", method="card", request_id="gc-1"
    )
    assert replay.card.id == issued.card.id and replay.code is None
    with pytest.raises(ValidationError):
        issue_gift_card(memory_store, amount_cents=1000, actor="desk", method="comp")
    comp = issue_gift_card(
        memory_store, amount_cents=1000, actor="desk", method="comp", note="prize"
    )
    assert comp.balance_cents == 1000
    on_account = issue_gift_card(
        memory_store,
        amount_cents=2500,
        actor="desk",
        method="on_account",
        purchaser_member_id=ada.id,
    )
    assert on_account.card.issue_charge_id is not None
    assert member_balance_cents(memory_store, ada.id) == 2500
    stored = memory_store.one("SELECT code_hash FROM gift_cards WHERE id = ?", (issued.card.id,))
    assert issued.code.replace("-", "") not in str(stored["code_hash"])


def test_lifecycle_reload_replace_expire(memory_store) -> None:  # type: ignore[no-untyped-def]
    from datetime import timedelta

    from kilnkeeper.errors import ConflictError
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_lifecycle import (
        expire_cards,
        freeze_card,
        reload_card,
        replace_card,
        unfreeze_card,
        void_card,
    )

    issued = issue_gift_card(memory_store, amount_cents=5000, actor="desk", now=NOW)
    card_id = issued.card.id
    freeze_card(memory_store, card_id, actor="desk", reason="reported lost")
    with pytest.raises(ConflictError):
        reload_card(memory_store, card_id, amount_cents=1000, actor="desk", now=NOW)
    unfreeze_card(memory_store, card_id, actor="desk")
    reload_card(memory_store, card_id, amount_cents=1000, actor="desk", now=NOW)
    assert card_balance(memory_store, card_id) == 6000
    replacement = replace_card(memory_store, card_id, actor="desk", reason="lost", now=NOW)
    assert replacement.balance_cents == 6000 and replacement.code is not None
    assert card_balance(memory_store, card_id) == 0
    later = NOW + timedelta(days=800)
    assert [c.id for c in expire_cards(memory_store, actor="desk", now=later)] == [
        replacement.card.id
    ]
    assert expire_cards(memory_store, actor="desk", now=later) == []
    assert card_balance(memory_store, replacement.card.id) == 0
    other = issue_gift_card(memory_store, amount_cents=700, actor="desk", now=NOW)
    void_card(memory_store, other.card.id, actor="desk", reason="fraud")
    assert card_balance(memory_store, other.card.id) == 0


def test_redeem_to_member_and_reverse(memory_store) -> None:  # type: ignore[no-untyped-def]
    from kilnkeeper.billing import create_charge, member_balance_cents, void_payment
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_redemption import redeem_to_member, reverse_redemption
    from kilnkeeper.members import create_member

    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor="desk")
    create_charge(
        memory_store,
        member_id=ada.id,
        kind="manual",
        amount_cents=3000,
        description="Workshop",
        actor="desk",
    )
    issued = issue_gift_card(memory_store, amount_cents=5000, actor="desk", now=NOW)
    assert issued.code is not None
    redemption = redeem_to_member(
        memory_store, code=issued.code, member_id=ada.id, amount_cents=3000, actor="desk", now=NOW
    )
    assert redemption.balance_cents == 2000
    assert member_balance_cents(memory_store, ada.id) == 0
    with pytest.raises(ConflictError):
        void_payment(memory_store, redemption.payment.id, actor="desk", reason="mistake")
    with pytest.raises(ConflictError):
        redeem_to_member(
            memory_store,
            code=issued.code,
            member_id=ada.id,
            amount_cents=2001,
            actor="desk",
            now=NOW,
        )
    reverse_redemption(memory_store, redemption.payment.id, actor="desk", reason="mistake", now=NOW)
    assert card_balance(memory_store, issued.card.id) == 5000
    assert member_balance_cents(memory_store, ada.id) == 3000


def test_reversal_onto_expired_card_extends_expiry(memory_store: Store) -> None:
    from datetime import datetime, timedelta, timezone

    from kilnkeeper.gift_cards import get_card, record_gift_event
    from kilnkeeper.gift_issue import issue_gift_card

    past = datetime(2027, 1, 1, tzinfo=timezone.utc)
    issued = issue_gift_card(
        memory_store,
        amount_cents=1000,
        actor="front-desk",
        now=past,
        expires_at=past + timedelta(days=1),
    )
    record_gift_event(
        memory_store,
        issued.card.id,
        kind="redeem",
        amount_cents=-1000,
        actor="front-desk",
        now=past,
    )
    later = past + timedelta(days=10)
    record_gift_event(
        memory_store,
        issued.card.id,
        kind="reversal",
        amount_cents=1000,
        actor="front-desk",
        now=later,
    )
    card = get_card(memory_store, issued.card.id)
    assert card.expires_at is not None and card.expires_at > later.isoformat().replace(
        "+00:00", "Z"
    )


def test_card_lookup_and_event_validation(memory_store) -> None:  # type: ignore[no-untyped-def]
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.gift_cards import get_card, get_card_by_code, list_cards, list_events
    from kilnkeeper.gift_issue import issue_gift_card

    issued = issue_gift_card(memory_store, amount_cents=3000, actor="desk", now=NOW)
    assert issued.code is not None
    assert get_card_by_code(memory_store, issued.code).id == issued.card.id
    with pytest.raises(ValidationError, match="no gift card"):
        get_card(memory_store, 9999)
    with pytest.raises(NotFoundError):
        get_card_by_code(memory_store, generate_code())
    assert [c.id for c in list_cards(memory_store, status="active")] == [issued.card.id]
    events = list_events(memory_store, issued.card.id)
    assert events[0].to_dict()["kind"] == "issue"
    from kilnkeeper.gift_cards import record_gift_event

    for kind, amount in (("bogus", 1), ("issue", 0), ("issue", -1), ("redeem", 1)):
        with pytest.raises(ValidationError):
            record_gift_event(
                memory_store, issued.card.id, kind=kind, amount_cents=amount, actor="desk"
            )
    with pytest.raises(ValidationError, match="together"):
        record_gift_event(
            memory_store,
            issued.card.id,
            kind="adjust",
            amount_cents=1,
            actor="desk",
            source_type="shop_sale",
        )


def test_direct_issue_refuses_refund_and_replacement_methods(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.gift_issue import issue_gift_card

    for method in ("refund", "replacement"):
        with pytest.raises(ValidationError, match="own flows"):
            issue_gift_card(memory_store, amount_cents=1000, actor="desk", method=method, now=NOW)


def test_adjust_gift_card_signed_with_note(memory_store: Store) -> None:
    from kilnkeeper.errors import ConflictError, ValidationError
    from kilnkeeper.gift_cards import adjust_gift_card, card_balance
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_lifecycle import void_card

    issued = issue_gift_card(memory_store, amount_cents=5000, actor="desk")
    card_id = issued.card.id
    with pytest.raises(ValidationError, match="note"):
        adjust_gift_card(memory_store, card_id, amount_cents=500, actor="desk", note=" ")
    with pytest.raises(ConflictError, match="negative"):
        adjust_gift_card(memory_store, card_id, amount_cents=-6000, actor="desk", note="fix")
    event = adjust_gift_card(
        memory_store, card_id, amount_cents=500, actor="desk", note="desk under-issued"
    )
    assert event.kind == "adjust"
    assert card_balance(memory_store, card_id) == 5500
    adjust_gift_card(memory_store, card_id, amount_cents=-500, actor="desk", note="reversed")
    assert card_balance(memory_store, card_id) == 5000
    void_card(memory_store, card_id, actor="desk", reason="fraud")
    with pytest.raises(ConflictError, match="cannot be adjusted"):
        adjust_gift_card(memory_store, card_id, amount_cents=100, actor="desk", note="revive")


def test_adjust_frozen_card_refused(memory_store: Store) -> None:
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.gift_cards import adjust_gift_card
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_lifecycle import freeze_card

    issued = issue_gift_card(memory_store, amount_cents=5000, actor="desk")
    freeze_card(memory_store, issued.card.id, actor="desk", reason="reported lost")
    with pytest.raises(ConflictError, match="cannot be adjusted"):
        adjust_gift_card(
            memory_store, issued.card.id, amount_cents=500, actor="desk", note="top up"
        )


def test_redeem_request_id_member_mismatch(memory_store: Store) -> None:
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_redemption import redeem_to_member
    from kilnkeeper.members import create_member

    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor="desk")
    bo = create_member(memory_store, name="Bo", email="bo@example.org", actor="desk")
    issued = issue_gift_card(memory_store, amount_cents=5000, actor="desk")
    assert issued.code is not None
    redeem_to_member(
        memory_store,
        code=issued.code,
        member_id=ada.id,
        amount_cents=1000,
        actor="desk",
        request_id="r1",
    )
    with pytest.raises(ConflictError, match="different member"):
        redeem_to_member(
            memory_store,
            code=issued.code,
            member_id=bo.id,
            amount_cents=1000,
            actor="desk",
            request_id="r1",
        )


def test_issue_left_purchaser_refused(memory_store: Store) -> None:
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.members import create_member, set_member_status

    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor="desk")
    set_member_status(memory_store, ada.id, "left", actor="desk")
    with pytest.raises(ConflictError, match="has left"):
        issue_gift_card(memory_store, amount_cents=1000, actor="desk", purchaser_member_id=ada.id)
