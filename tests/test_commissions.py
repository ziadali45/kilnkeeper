from __future__ import annotations

import pytest

from kilnkeeper.commissions import (
    create_commission,
    get_commission,
    list_commissions,
    update_commission,
)
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import create_member, set_member_status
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
