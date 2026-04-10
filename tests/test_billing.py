import pytest

from kilnkeeper.billing import (
    create_charge,
    list_charges,
    member_balance_cents,
    record_payment,
    void_charge,
    void_payment,
)
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.statements import member_statement
from kilnkeeper.store import Store

ACTOR = "front-desk"


@pytest.fixture()
def member_id(memory_store: Store) -> int:
    return create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR).id


def charge(store: Store, member_id: int, cents: int = 1200, **overrides: object) -> object:
    kwargs: dict[str, object] = {
        "member_id": member_id,
        "kind": "manual",
        "amount_cents": cents,
        "description": "Glaze workshop",
        "actor": ACTOR,
    }
    kwargs.update(overrides)
    return create_charge(store, **kwargs)  # type: ignore[arg-type]


def test_balance_is_charges_minus_payments(memory_store: Store, member_id: int) -> None:
    assert member_balance_cents(memory_store, member_id) == 0
    charge(memory_store, member_id, 1200)
    charge(memory_store, member_id, 350, description="Clay bag")
    record_payment(memory_store, member_id=member_id, amount_cents=1000, actor=ACTOR)
    assert member_balance_cents(memory_store, member_id) == 550


def test_sourced_charge_is_idempotent(memory_store: Store, member_id: int) -> None:
    first = charge(
        memory_store,
        member_id,
        1200,
        kind="booking",
        description="Wheel booking",
        source_type="booking",
        source_id=7,
    )
    second = charge(
        memory_store,
        member_id,
        1200,
        kind="booking",
        description="Wheel booking (retry)",
        source_type="booking",
        source_id=7,
    )
    assert first.id == second.id  # type: ignore[attr-defined]
    assert member_balance_cents(memory_store, member_id) == 1200
    # Same source, different kind is a different charge.
    charge(
        memory_store,
        member_id,
        600,
        kind="cancellation",
        description="Late cancellation",
        source_type="booking",
        source_id=7,
    )
    assert member_balance_cents(memory_store, member_id) == 1800


def test_charge_validation(memory_store: Store, member_id: int) -> None:
    with pytest.raises(ValidationError):
        charge(memory_store, member_id, 0)
    with pytest.raises(ValidationError):
        charge(memory_store, member_id, -500)  # manual may not be negative
    with pytest.raises(ValidationError):
        charge(memory_store, member_id, 500, description="  ")
    with pytest.raises(ValidationError):
        charge(memory_store, member_id, 500, source_type="booking")  # source_id missing
    adjustment = charge(
        memory_store, member_id, -500, kind="adjustment", description="Goodwill credit"
    )
    assert adjustment.amount_cents == -500  # type: ignore[attr-defined]
    assert member_balance_cents(memory_store, member_id) == -500


def test_payment_validation(memory_store: Store, member_id: int) -> None:
    with pytest.raises(ValidationError):
        record_payment(memory_store, member_id=member_id, amount_cents=0, actor=ACTOR)
    with pytest.raises(ValidationError):
        record_payment(
            memory_store, member_id=member_id, amount_cents=100, method="barter", actor=ACTOR
        )


def test_voiding_restores_balance_and_is_audited(memory_store: Store, member_id: int) -> None:
    entry = charge(memory_store, member_id, 1200)
    payment = record_payment(memory_store, member_id=member_id, amount_cents=1200, actor=ACTOR)
    assert member_balance_cents(memory_store, member_id) == 0
    void_payment(memory_store, payment.id, actor=ACTOR, reason="card declined later")
    assert member_balance_cents(memory_store, member_id) == 1200
    void_charge(memory_store, entry.id, actor=ACTOR, reason="charged twice")  # type: ignore[attr-defined]
    assert member_balance_cents(memory_store, member_id) == 0
    with pytest.raises(ConflictError):
        void_charge(memory_store, entry.id, actor=ACTOR, reason="again")  # type: ignore[attr-defined]
    with pytest.raises(ValidationError):
        void_payment(memory_store, payment.id, actor=ACTOR, reason=" ")
    assert list_charges(memory_store, member_id=member_id) == []
    assert len(list_charges(memory_store, member_id=member_id, include_voided=True)) == 1


def test_statement_running_balance(memory_store: Store, member_id: int) -> None:
    charge(memory_store, member_id, 1200)
    record_payment(memory_store, member_id=member_id, amount_cents=500, method="card", actor=ACTOR)
    voided = charge(memory_store, member_id, 999, description="Mistake")
    void_charge(memory_store, voided.id, actor=ACTOR, reason="wrong member")  # type: ignore[attr-defined]
    entries = member_statement(memory_store, member_id)
    assert [entry.amount_cents for entry in entries] == [1200, -500, 0]
    assert [entry.running_balance_cents for entry in entries] == [1200, 700, 700]
    assert entries[-1].voided is True
    assert entries[0].to_dict()["amount"] == "12.00"


def test_sourced_payment_replays_and_conflicts(memory_store: Store, member_id: int) -> None:
    first = record_payment(
        memory_store,
        member_id=member_id,
        amount_cents=700,
        actor=ACTOR,
        method="gift_card",
        source_type="gift_card_event",
        source_id=42,
    )
    again = record_payment(
        memory_store,
        member_id=member_id,
        amount_cents=700,
        actor=ACTOR,
        method="gift_card",
        source_type="gift_card_event",
        source_id=42,
    )
    assert again.id == first.id
    assert member_balance_cents(memory_store, member_id) == -700
    with pytest.raises(ConflictError):
        record_payment(
            memory_store,
            member_id=member_id,
            amount_cents=701,
            actor=ACTOR,
            method="gift_card",
            source_type="gift_card_event",
            source_id=42,
        )
    with pytest.raises(ValidationError):
        record_payment(
            memory_store, member_id=member_id, amount_cents=100, actor=ACTOR, method="gift_card"
        )


def test_charge_source_and_amount_validation(memory_store: Store, member_id: int) -> None:
    with pytest.raises(ValidationError, match="source_type"):
        charge(memory_store, member_id, source_type="bogus", source_id=99999)
    with pytest.raises(ValidationError, match="integer"):
        charge(memory_store, member_id, 10.5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="integer"):
        charge(memory_store, member_id, True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="large"):
        charge(memory_store, member_id, 10**18)


def test_payment_amount_validation(memory_store: Store, member_id: int) -> None:
    with pytest.raises(ValidationError, match="integer"):
        record_payment(
            memory_store,
            member_id=member_id,
            amount_cents=10.5,
            actor=ACTOR,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError, match="source_type"):
        record_payment(
            memory_store,
            member_id=member_id,
            amount_cents=100,
            actor=ACTOR,
            source_type="bogus",
            source_id=1,
        )
