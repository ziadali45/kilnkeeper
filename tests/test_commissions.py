from __future__ import annotations

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.commission_cancel import cancel_commission
from kilnkeeper.commission_milestones import (
    add_milestone,
    complete_milestone,
    list_milestones,
    waive_milestone,
)
from kilnkeeper.commission_money import commission_money, pay_commission, pay_refund
from kilnkeeper.commission_pieces import link_piece, list_commission_pieces, unlink_piece
from kilnkeeper.commissions import (
    accept_commission,
    create_commission,
    deliver_commission,
    get_commission,
    list_commissions,
    mark_ready,
    start_commission,
    update_commission,
)
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.pieces import create_piece, get_piece
from kilnkeeper.store import Store

ACTOR = "desk"


def _client(store: Store) -> int:
    return create_member(store, name="Ada", email="ada@example.org", actor=ACTOR).id


def test_create_and_update_quoted(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store,
        client,
        title="Dinner set",
        total_price_cents=10_000,
        actor=ACTOR,
        quantity=6,
        nonrefundable_deposit_percent=20,
        cancellation_fee_percent=10,
    )
    assert commission.status == "quoted"
    assert commission.deposit_due_cents == 5_000
    updated = update_commission(
        memory_store,
        commission.id,
        actor=ACTOR,
        total_price_cents=12_000,
        deposit_percent=25,
    )
    assert updated.deposit_due_cents == 3_000
    assert get_commission(memory_store, commission.id) == updated
    assert [c.id for c in list_commissions(memory_store, status="quoted")] == [commission.id]
    assert list_commissions(memory_store, client_member_id=999) == []


def test_create_guards(memory_store: Store) -> None:
    client = _client(memory_store)
    with pytest.raises(ValidationError):
        create_commission(memory_store, client, title=" ", total_price_cents=100, actor=ACTOR)
    with pytest.raises(ValidationError):
        create_commission(memory_store, client, title="Vase", total_price_cents=0, actor=ACTOR)
    with pytest.raises(ValidationError):
        create_commission(
            memory_store,
            client,
            title="Vase",
            total_price_cents=100,
            actor=ACTOR,
            deposit_percent=101,
        )
    set_member_status(memory_store, client, "left", actor=ACTOR)
    with pytest.raises(ConflictError):
        create_commission(memory_store, client, title="Vase", total_price_cents=100, actor=ACTOR)


def test_accept_pay_start_and_milestones(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Dinner set", total_price_cents=10_000, actor=ACTOR
    )
    milestone = add_milestone(
        memory_store, commission.id, name="Thrown", actor=ACTOR, amount_cents=2_000
    )
    with pytest.raises(ConflictError):
        add_milestone(memory_store, commission.id, name="Too much", actor=ACTOR, amount_cents=3_001)
    accepted = accept_commission(memory_store, commission.id, actor=ACTOR)
    assert accepted.status == "accepted"
    assert member_balance_cents(memory_store, client) == 5_000
    with pytest.raises(ConflictError):
        start_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=5_000, actor=ACTOR)
    money = commission_money(memory_store, commission.id)
    assert money.deposit_paid_cents == 5_000
    assert money.billed_cents == 5_000
    assert money.balance_due_cents == 0
    started = start_commission(memory_store, commission.id, actor=ACTOR)
    assert started.status == "in_progress"
    done = complete_milestone(memory_store, commission.id, milestone.id, actor=ACTOR)
    assert done.status == "done"
    assert done.charge_id is not None
    # Idempotent completion does not double-charge.
    complete_milestone(memory_store, commission.id, milestone.id, actor=ACTOR)
    money = commission_money(memory_store, commission.id)
    assert money.billed_cents == 7_000
    assert money.balance_due_cents == 2_000
    with pytest.raises(ConflictError):
        pay_commission(memory_store, commission.id, amount_cents=5_001, actor=ACTOR)


def test_waive_deposit_and_milestone(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=4_000, actor=ACTOR
    )
    milestone = add_milestone(
        memory_store, commission.id, name="Glazed", actor=ACTOR, amount_cents=1_000
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ValidationError):
        start_commission(memory_store, commission.id, actor=ACTOR, waive_deposit=True)
    started = start_commission(
        memory_store,
        commission.id,
        actor=ACTOR,
        waive_deposit=True,
        waiver_reason="trusted client",
    )
    assert started.deposit_waived_at is not None
    waived = waive_milestone(memory_store, commission.id, milestone.id, actor=ACTOR)
    assert waived.status == "waived"
    assert [m.status for m in list_milestones(memory_store, commission.id)] == ["waived"]


def test_ready_and_deliver(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=5_000, actor=ACTOR)
    start_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        mark_ready(memory_store, commission.id, actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor=ACTOR,
        initial_state="ready",
    )
    link_piece(memory_store, commission.id, piece.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        link_piece(memory_store, commission.id, piece.id, actor=ACTOR)
    ready = mark_ready(memory_store, commission.id, actor=ACTOR)
    assert ready.status == "ready"
    money = commission_money(memory_store, commission.id)
    assert money.billed_cents == 10_000
    assert money.balance_due_cents == 5_000
    with pytest.raises(ConflictError):
        deliver_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=5_000, actor=ACTOR)
    delivered = deliver_commission(memory_store, commission.id, actor=ACTOR)
    assert delivered.status == "delivered"
    assert get_piece(memory_store, piece.id).state == "picked_up"
    assert len(list_commission_pieces(memory_store, commission.id)) == 1


def test_unlink_piece(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Bowl", total_price_cents=2_000, actor=ACTOR
    )
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Bowl",
        clay_body="stoneware",
        weight_grams=400,
        actor=ACTOR,
    )
    link_piece(memory_store, commission.id, piece.id, actor=ACTOR)
    unlink_piece(memory_store, commission.id, piece.id, actor=ACTOR, reason="cracked")
    assert list_commission_pieces(memory_store, commission.id) == []
    assert len(list_commission_pieces(memory_store, commission.id, active_only=False)) == 1
    with pytest.raises(ConflictError):
        unlink_piece(memory_store, commission.id, piece.id, actor=ACTOR, reason="again")


def _terms_commission(store: Store, client: int) -> int:
    commission = create_commission(
        store,
        client,
        title="Dinner set",
        total_price_cents=10_000,
        actor=ACTOR,
        nonrefundable_deposit_percent=20,
        cancellation_fee_percent=10,
    )
    return commission.id


def test_cancel_before_start_refunds_most_deposit(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    accept_commission(memory_store, commission_id, actor=ACTOR)
    pay_commission(memory_store, commission_id, amount_cents=5_000, actor=ACTOR)
    result = cancel_commission(memory_store, commission_id, actor=ACTOR, reason="changed mind")
    # Earned: 20% of the 5000 deposit = 1000; refund due 4000.
    assert result.earned_cents == 1_000
    assert result.refund_due_cents == 4_000
    assert result.commission.status == "cancelled"
    assert member_balance_cents(memory_store, client) == -4_000
    money = commission_money(memory_store, commission_id)
    assert money.billed_cents == 1_000
    assert money.refund_due_unpaid_cents == 4_000


def test_cancel_in_progress_keeps_deposit_milestone_and_fee(
    memory_store: Store,
) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    milestone = add_milestone(
        memory_store, commission_id, name="Thrown", actor=ACTOR, amount_cents=2_000
    )
    accept_commission(memory_store, commission_id, actor=ACTOR)
    pay_commission(memory_store, commission_id, amount_cents=5_000, actor=ACTOR)
    start_commission(memory_store, commission_id, actor=ACTOR)
    complete_milestone(memory_store, commission_id, milestone.id, actor=ACTOR)
    result = cancel_commission(memory_store, commission_id, actor=ACTOR, reason="moved away")
    # Earned: full deposit 5000 + milestone 2000 + 10% fee 1000 = 8000.
    assert result.earned_cents == 8_000
    assert result.refund_due_cents == 0
    assert member_balance_cents(memory_store, client) == 3_000


def test_refund_payout_clears_member_credit(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    accept_commission(memory_store, commission_id, actor=ACTOR)
    pay_commission(memory_store, commission_id, amount_cents=5_000, actor=ACTOR)
    cancel_commission(memory_store, commission_id, actor=ACTOR, reason="changed mind")
    assert member_balance_cents(memory_store, client) == -4_000
    pay_refund(memory_store, commission_id, actor=ACTOR)
    # Cash paid out: no phantom credit remains on the account.
    assert member_balance_cents(memory_store, client) == 0
    money = commission_money(memory_store, commission_id)
    assert money.balance_due_cents == 0
    assert money.refund_due_unpaid_cents == 0
    with pytest.raises(ConflictError):
        pay_refund(memory_store, commission_id, actor=ACTOR)


def test_milestone_cannot_complete_before_start(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    milestone = add_milestone(
        memory_store, commission_id, name="Thrown", actor=ACTOR, amount_cents=1_000
    )
    accept_commission(memory_store, commission_id, actor=ACTOR)
    with pytest.raises(ConflictError):
        complete_milestone(memory_store, commission_id, milestone.id, actor=ACTOR)
    result = cancel_commission(memory_store, commission_id, actor=ACTOR, reason="no deposit")
    # Pre-start terms only: 20% of the deposit, no fee, no milestone.
    assert result.earned_cents == 1_000


def test_cracked_piece_does_not_count_toward_quantity(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=5_000, actor=ACTOR)
    start_commission(memory_store, commission.id, actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor=ACTOR,
        initial_state="cracked",
    )
    link_piece(memory_store, commission.id, piece.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        mark_ready(memory_store, commission.id, actor=ACTOR)
    ready = mark_ready(
        memory_store, commission.id, actor=ACTOR, allow_short=True, short_reason="cracked"
    )
    assert ready.status == "ready"


def test_blank_title_and_garbage_due_date_refused(memory_store: Store) -> None:
    client = _client(memory_store)
    with pytest.raises(ValidationError):
        create_commission(
            memory_store,
            client,
            title="Vase",
            total_price_cents=1_000,
            actor=ACTOR,
            due_on="banana",
        )
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=1_000, actor=ACTOR
    )
    with pytest.raises(ValidationError):
        update_commission(memory_store, commission.id, actor=ACTOR, title="   ")
    with pytest.raises(ValidationError):
        update_commission(memory_store, commission.id, actor=ACTOR, due_on="2026-13-01")


def test_waive_keeps_note_and_refuses_cancelled(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    milestone = add_milestone(
        memory_store, commission_id, name="Glaze", actor=ACTOR, note="tenmoku"
    )
    waived = waive_milestone(
        memory_store, commission_id, milestone.id, actor=ACTOR, reason="client supplied"
    )
    assert "tenmoku" in waived.note
    assert "client supplied" in waived.note
    other = add_milestone(memory_store, commission_id, name="Fire", actor=ACTOR)
    cancel_commission(memory_store, commission_id, actor=ACTOR, reason="stop")
    with pytest.raises(ConflictError):
        waive_milestone(memory_store, commission_id, other.id, actor=ACTOR)
    with pytest.raises(ValidationError):
        add_milestone(memory_store, commission_id, name="X", actor=ACTOR, due_on="soon")


def test_explicit_wrong_payment_role_refused(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    accept_commission(memory_store, commission_id, actor=ACTOR)
    with pytest.raises(ValidationError):
        pay_commission(
            memory_store, commission_id, amount_cents=5_000, actor=ACTOR, role="installment"
        )
    pay_commission(memory_store, commission_id, amount_cents=5_000, actor=ACTOR, role="deposit")
    start_commission(memory_store, commission_id, actor=ACTOR)


def test_pay_commission_request_id_replays(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    accept_commission(memory_store, commission_id, actor=ACTOR)
    first = pay_commission(
        memory_store, commission_id, amount_cents=2_500, actor=ACTOR, request_id="pay-1"
    )
    again = pay_commission(
        memory_store, commission_id, amount_cents=2_500, actor=ACTOR, request_id="pay-1"
    )
    assert again.id == first.id
    assert commission_money(memory_store, commission_id).paid_cents == 2_500
    with pytest.raises(ConflictError):
        pay_commission(
            memory_store, commission_id, amount_cents=2_600, actor=ACTOR, request_id="pay-1"
        )


def test_delivery_audit_names_pieces_not_picked_up(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=10_000, actor=ACTOR)
    start_commission(memory_store, commission.id, actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor=ACTOR,
        initial_state="cracked",
    )
    link_piece(memory_store, commission.id, piece.id, actor=ACTOR)
    mark_ready(memory_store, commission.id, actor=ACTOR, allow_short=True, short_reason="cracked")
    deliver_commission(memory_store, commission.id, actor=ACTOR)
    row = memory_store.one("SELECT detail FROM audit_log WHERE action = 'commission.delivered'")
    assert row is not None
    assert f'"not_picked_up_piece_ids": [{piece.id}]' in str(row["detail"])


def test_cancel_reports_unapplied_disposition(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Set",
        clay_body="stoneware",
        weight_grams=400,
        actor=ACTOR,
        initial_state="bisque_queued",
    )
    link_piece(memory_store, commission_id, piece.id, actor=ACTOR)
    result = cancel_commission(
        memory_store, commission_id, actor=ACTOR, reason="stop", piece_disposition="discard"
    )
    assert result.disposition_outcomes == (
        {"piece_id": piece.id, "state_before": "bisque_queued", "applied": False},
    )
    assert get_piece(memory_store, piece.id).state == "bisque_queued"


def test_unlink_refused_after_cancellation(memory_store: Store) -> None:
    client = _client(memory_store)
    commission_id = _terms_commission(memory_store, client)
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Set",
        clay_body="stoneware",
        weight_grams=400,
        actor=ACTOR,
    )
    link_piece(memory_store, commission_id, piece.id, actor=ACTOR)
    cancel_commission(memory_store, commission_id, actor=ACTOR, reason="stop")
    with pytest.raises(ConflictError):
        unlink_piece(memory_store, commission_id, piece.id, actor=ACTOR, reason="rewrite")


def test_commission_gift_card_tender(memory_store: Store) -> None:
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card

    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    issued = issue_gift_card(memory_store, amount_cents=5_000, actor=ACTOR)
    assert issued.code is not None
    payment = pay_commission(
        memory_store, commission.id, amount_cents=5_000, actor=ACTOR, gift_card=issued.code
    )
    assert payment.method == "gift_card"
    assert card_balance(memory_store, issued.card.id) == 0
    assert member_balance_cents(memory_store, client) == 0
    assert commission_money(memory_store, commission.id).deposit_paid_cents == 5_000


def test_milestone_guards(memory_store: Store) -> None:
    from kilnkeeper.commission_milestones import get_milestone
    from kilnkeeper.errors import NotFoundError

    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Set", total_price_cents=10_000, actor=ACTOR
    )
    with pytest.raises(ValidationError, match="blank"):
        add_milestone(memory_store, commission.id, name=" ", actor=ACTOR)
    with pytest.raises(ValidationError, match="negative"):
        add_milestone(memory_store, commission.id, name="X", actor=ACTOR, amount_cents=-1)
    with pytest.raises(ConflictError, match="exceeds"):
        add_milestone(memory_store, commission.id, name="X", actor=ACTOR, amount_cents=9_999)
    with pytest.raises(NotFoundError):
        get_milestone(memory_store, 9999)
    first = add_milestone(
        memory_store, commission.id, name="Thrown", actor=ACTOR, amount_cents=1000
    )
    second = add_milestone(
        memory_store, commission.id, name="Glazed", actor=ACTOR, amount_cents=1000
    )
    assert first.to_dict()["sequence"] == 1
    other = create_commission(
        memory_store, client, title="Other", total_price_cents=1000, actor=ACTOR
    )
    with pytest.raises(NotFoundError, match="does not belong"):
        complete_milestone(memory_store, other.id, first.id, actor=ACTOR)
    with pytest.raises(NotFoundError, match="does not belong"):
        waive_milestone(memory_store, other.id, first.id, actor=ACTOR)
    with pytest.raises(ConflictError, match="only once work has started"):
        complete_milestone(memory_store, commission.id, first.id, actor=ACTOR)
    waived = waive_milestone(memory_store, commission.id, second.id, actor=ACTOR, reason="skip")
    assert waive_milestone(memory_store, commission.id, second.id, actor=ACTOR) == waived
    with pytest.raises(ConflictError, match="waived"):
        complete_milestone(memory_store, commission.id, second.id, actor=ACTOR)
    assert [m.id for m in list_milestones(memory_store, commission.id)] == [first.id, second.id]


def test_cancel_dispositions_and_guards(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    with pytest.raises(ValidationError, match="reason"):
        cancel_commission(memory_store, commission.id, actor=ACTOR, reason=" ")
    with pytest.raises(ValidationError, match="piece_disposition"):
        cancel_commission(
            memory_store, commission.id, actor=ACTOR, reason="x", piece_disposition="burn"
        )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=client,
        title="Vase",
        clay_body="stoneware",
        weight_grams=500,
        actor=ACTOR,
        initial_state="ready",
    )
    link_piece(memory_store, commission.id, piece.id, actor=ACTOR)
    cancelled = cancel_commission(
        memory_store,
        commission.id,
        actor=ACTOR,
        reason="client left",
        piece_disposition="returned_as_is",
    )
    payload = cancelled.to_dict()
    assert payload["disposition_outcomes"][0]["applied"] is True  # type: ignore[index]
    assert get_piece(memory_store, piece.id).state == "picked_up"
    with pytest.raises(ConflictError, match="cannot cancel"):
        cancel_commission(memory_store, commission.id, actor=ACTOR, reason="again")
    second = create_commission(
        memory_store, client, title="Bowl", total_price_cents=5000, actor=ACTOR
    )
    accept_commission(memory_store, second.id, actor=ACTOR)
    thrown = create_piece(
        memory_store,
        member_id=client,
        title="Bowl",
        clay_body="stoneware",
        weight_grams=300,
        actor=ACTOR,
    )
    link_piece(memory_store, second.id, thrown.id, actor=ACTOR)
    cancel_commission(
        memory_store, second.id, actor=ACTOR, reason="no", piece_disposition="discard"
    )
    assert get_piece(memory_store, thrown.id).state == "discarded"


def test_payment_role_other_is_rejected(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ValidationError, match="unknown payment role"):
        pay_commission(memory_store, commission.id, amount_cents=100, actor=ACTOR, role="other")


def test_create_update_guards(memory_store: Store) -> None:
    from kilnkeeper.errors import NotFoundError

    client = _client(memory_store)
    with pytest.raises(ValidationError):
        create_commission(
            memory_store,
            client,
            title="Vase",
            total_price_cents=100,
            actor=ACTOR,
            quantity=0,
        )
    with pytest.raises(NotFoundError):
        create_commission(
            memory_store,
            client,
            title="Vase",
            total_price_cents=100,
            actor=ACTOR,
            maker_member_id=999,
        )
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    with pytest.raises(NotFoundError):
        update_commission(memory_store, commission.id, actor=ACTOR, maker_member_id=999)
    with pytest.raises(ValidationError):
        update_commission(memory_store, commission.id, actor=ACTOR, total_price_cents=0)
    assert get_commission(memory_store, commission.id).total_price_cents == 10_000
    accept_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ConflictError, match="frozen"):
        update_commission(memory_store, commission.id, actor=ACTOR, title="New")
    noted = update_commission(memory_store, commission.id, actor=ACTOR, notes="glaze: ash")
    assert noted.notes == "glaze: ash"
    assert noted.total_price_cents == 10_000


def test_transition_guards(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    with pytest.raises(ConflictError):
        start_commission(memory_store, commission.id, actor=ACTOR)
    accept_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ConflictError, match="only quoted"):
        accept_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        mark_ready(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ValidationError):
        mark_ready(memory_store, commission.id, actor=ACTOR, allow_short=True)
    with pytest.raises(ValidationError):
        deliver_commission(memory_store, commission.id, actor=ACTOR, allow_balance_due=True)
    with pytest.raises(ConflictError):
        deliver_commission(memory_store, commission.id, actor=ACTOR)
    assert get_commission(memory_store, commission.id).status == "accepted"


def test_milestone_sequence_and_zero_amount(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Set", total_price_cents=10_000, actor=ACTOR
    )
    first = add_milestone(memory_store, commission.id, name="Thrown", actor=ACTOR)
    second = add_milestone(
        memory_store, commission.id, name="Glazed", actor=ACTOR, amount_cents=1_000
    )
    accept_commission(memory_store, commission.id, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=5_000, actor=ACTOR)
    start_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        complete_milestone(memory_store, commission.id, second.id, actor=ACTOR)
    done = complete_milestone(memory_store, commission.id, first.id, actor=ACTOR)
    assert done.status == "done"
    assert done.charge_id is None
    assert member_balance_cents(memory_store, client) == 0
    with pytest.raises(ConflictError):
        waive_milestone(memory_store, commission.id, first.id, actor=ACTOR)


def test_money_guards_and_installment(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    with pytest.raises(ConflictError):
        pay_commission(memory_store, commission.id, amount_cents=100, actor=ACTOR)
    accept_commission(memory_store, commission.id, actor=ACTOR)
    with pytest.raises(ValidationError):
        pay_commission(memory_store, commission.id, amount_cents=0, actor=ACTOR)
    with pytest.raises(ValidationError):
        pay_commission(memory_store, commission.id, amount_cents=100, actor=ACTOR, request_id=" ")
    pay_commission(memory_store, commission.id, amount_cents=5_000, actor=ACTOR)
    pay_commission(memory_store, commission.id, amount_cents=1_000, actor=ACTOR)
    money = commission_money(memory_store, commission.id)
    assert money.deposit_paid_cents == 5_000
    assert money.paid_cents == 6_000
    with pytest.raises(ValidationError):
        pay_refund(memory_store, commission.id, actor=ACTOR, method="cheque")
    with pytest.raises(ConflictError):
        pay_refund(memory_store, commission.id, actor=ACTOR)


def test_cancelled_commission_is_terminal(memory_store: Store) -> None:
    client = _client(memory_store)
    commission = create_commission(
        memory_store, client, title="Vase", total_price_cents=10_000, actor=ACTOR
    )
    cancel_commission(memory_store, commission.id, actor=ACTOR, reason="changed mind")
    with pytest.raises(ConflictError):
        add_milestone(memory_store, commission.id, name="Late", actor=ACTOR)
    with pytest.raises(ConflictError):
        cancel_commission(memory_store, commission.id, actor=ACTOR, reason="again")
    with pytest.raises(ConflictError, match="cannot be edited"):
        update_commission(memory_store, commission.id, actor=ACTOR, notes="late")
    assert get_commission(memory_store, commission.id).status == "cancelled"


def test_commission_due_and_maker_guards(memory_store: Store) -> None:
    client = _client(memory_store)
    with pytest.raises(ValidationError, match="in the past"):
        create_commission(
            memory_store,
            client,
            title="Vase",
            total_price_cents=10000,
            actor=ACTOR,
            due_on="2020-01-01",
        )
    with pytest.raises(ConflictError, match="themselves"):
        create_commission(
            memory_store,
            client,
            title="Vase",
            total_price_cents=10000,
            actor=ACTOR,
            maker_member_id=client,
        )
