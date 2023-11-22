from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.membership_plans import create_plan, retire_plan
from kilnkeeper.memberships import (
    allowance_balance,
    allowance_events,
    consume_allowance,
    release_allowance,
    renew_period,
    sell_period,
)
from kilnkeeper.statements import member_statement
from kilnkeeper.store import Store

ACTOR = "front-desk"
UTC = timezone.utc
START = datetime(2027, 3, 1, 9, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    plan = create_plan(
        memory_store,
        name="Monthly Maker",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=600,
        included_firing_units=10,
        max_freeze_days=14,
        grace_days=7,
        actor=ACTOR,
    )
    return {"member": member.id, "plan": plan.id}


def test_sell_period_grants_allowance_and_charges_fee(
    memory_store: Store, studio: dict[str, int]
) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    assert period.window.start == START
    assert period.window.end == START + timedelta(days=30)
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 600
    assert allowance_balance(memory_store, period.id, "firing_units") == 10
    assert [event.kind for event in allowance_events(memory_store, period.id)] == [
        "grant",
        "grant",
    ]
    charges = list_charges(memory_store, member_id=studio["member"])
    assert [(c.kind, c.amount_cents) for c in charges] == [("membership", 9000)]
    assert member_balance_cents(memory_store, studio["member"]) == 9000
    statement = member_statement(memory_store, studio["member"])
    assert statement[-1].running_balance_cents == 9000


def test_sell_snapshots_plan_terms(memory_store: Store, studio: dict[str, int]) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    retire_plan(memory_store, studio["plan"], actor=ACTOR)
    assert period.price_cents == 9000
    assert period.included_wheel_minutes == 600
    with pytest.raises(ConflictError):
        sell_period(
            memory_store,
            member_id=studio["member"],
            plan_id=studio["plan"],
            actor=ACTOR,
            starts_at=START + timedelta(days=40),
        )


def test_overlapping_period_refused_touching_allowed(
    memory_store: Store, studio: dict[str, int]
) -> None:
    first = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    with pytest.raises(ConflictError) as caught:
        sell_period(
            memory_store,
            member_id=studio["member"],
            plan_id=studio["plan"],
            actor=ACTOR,
            starts_at=START + timedelta(days=29),
        )
    assert caught.value.details["period_id"] == first.id
    renewed = renew_period(memory_store, member_id=studio["member"], actor=ACTOR)
    assert renewed.window.start == first.window.end
    assert allowance_balance(memory_store, renewed.id, "wheel_minutes") == 600


def test_renew_without_period_conflicts(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(ConflictError):
        renew_period(memory_store, member_id=studio["member"], actor=ACTOR)


def test_left_member_cannot_buy_paused_can(memory_store: Store, studio: dict[str, int]) -> None:
    set_member_status(memory_store, studio["member"], "paused", actor=ACTOR)
    sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    other = create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    set_member_status(memory_store, other.id, "left", actor=ACTOR)
    with pytest.raises(ConflictError):
        sell_period(
            memory_store, member_id=other.id, plan_id=studio["plan"], actor=ACTOR, starts_at=START
        )


def test_zero_price_plan_raises_no_charge(memory_store: Store, studio: dict[str, int]) -> None:
    comped = create_plan(
        memory_store,
        name="Comped",
        price_cents=0,
        period_days=30,
        included_wheel_minutes=60,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=studio["member"], plan_id=comped.id, actor=ACTOR, starts_at=START
    )
    assert list_charges(memory_store, member_id=studio["member"]) == []
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 60
    assert allowance_balance(memory_store, period.id, "firing_units") == 0


def test_consume_and_release_are_idempotent_per_source(
    memory_store: Store, studio: dict[str, int]
) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    event = consume_allowance(
        memory_store,
        period_id=period.id,
        allowance="wheel_minutes",
        amount=120,
        source_type="booking",
        source_id=42,
        actor=ACTOR,
    )
    again = consume_allowance(
        memory_store,
        period_id=period.id,
        allowance="wheel_minutes",
        amount=120,
        source_type="booking",
        source_id=42,
        actor=ACTOR,
    )
    assert again.id == event.id
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 480
    with pytest.raises(ConflictError):
        consume_allowance(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            amount=60,
            source_type="booking",
            source_id=42,
            actor=ACTOR,
        )
    released = release_allowance(
        memory_store, allowance="wheel_minutes", source_type="booking", source_id=42, actor=ACTOR
    )
    assert released is not None and released.amount == 120
    released_again = release_allowance(
        memory_store, allowance="wheel_minutes", source_type="booking", source_id=42, actor=ACTOR
    )
    assert released_again is not None and released_again.id == released.id
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 600
    assert (
        release_allowance(
            memory_store,
            allowance="wheel_minutes",
            source_type="booking",
            source_id=99,
            actor=ACTOR,
        )
        is None
    )
    with pytest.raises(ValidationError):
        allowance_balance(memory_store, period.id, "table_minutes")
