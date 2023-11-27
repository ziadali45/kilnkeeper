"""Plan changes and cancellation: proration, carry cap, refund floor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.allowance import allowance_balance, consume_allowance
from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.membership_changes import cancel_period, change_plan
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import applicable_period, get_period, sell_period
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
        actor=ACTOR,
    )
    bigger = create_plan(
        memory_store,
        name="Studio Pro",
        price_cents=12000,
        period_days=30,
        included_wheel_minutes=300,
        included_firing_units=5,
        max_freeze_days=14,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START
    )
    return {"member": member.id, "plan": plan.id, "bigger": bigger.id, "period": period.id}


def test_change_plan_refunds_unelapsed_and_caps_carry(
    memory_store: Store, studio: dict[str, int]
) -> None:
    consume_allowance(
        memory_store,
        period_id=studio["period"],
        allowance="wheel_minutes",
        amount=120,
        source_type="booking",
        source_id=1,
        actor=ACTOR,
    )
    new_period = change_plan(
        memory_store,
        studio["period"],
        new_plan_id=studio["bigger"],
        actor=ACTOR,
        at=START + timedelta(days=10),
    )
    old = get_period(memory_store, studio["period"])
    assert old.window.end == START + timedelta(days=10)
    assert new_period.window.start == START + timedelta(days=10)
    # Unused wheel 480 carries capped at the new grant 300; firing 10 -> 5.
    assert allowance_balance(memory_store, new_period.id, "wheel_minutes") == 300 + 300
    assert allowance_balance(memory_store, new_period.id, "firing_units") == 5 + 5
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 480 - 300
    # 9000 - 6000 refund + 12000 new plan.
    assert member_balance_cents(memory_store, studio["member"]) == 15000
    adjustments = [
        c for c in list_charges(memory_store, member_id=studio["member"]) if c.kind == "adjustment"
    ]
    assert [c.amount_cents for c in adjustments] == [-6000]
    assert applicable_period(memory_store, studio["member"], START + timedelta(days=11)).id == (  # type: ignore[union-attr]
        new_period.id
    )


def test_change_plan_refund_rounds_half_up(memory_store: Store, studio: dict[str, int]) -> None:
    member = create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    short = create_plan(
        memory_store, name="Three Day", price_cents=1000, period_days=3, actor=ACTOR
    )
    period = sell_period(
        memory_store, member_id=member.id, plan_id=short.id, actor=ACTOR, starts_at=START
    )
    change_plan(
        memory_store,
        period.id,
        new_plan_id=studio["bigger"],
        actor=ACTOR,
        at=START + timedelta(days=1),
    )
    adjustments = [
        c for c in list_charges(memory_store, member_id=member.id) if c.kind == "adjustment"
    ]
    assert [c.amount_cents for c in adjustments] == [-667]  # 1000 * 2/3 = 666.67


def test_change_plan_guards(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        change_plan(
            memory_store, studio["period"], new_plan_id=studio["bigger"], actor=ACTOR, at=START
        )
    with pytest.raises(ValidationError):
        change_plan(
            memory_store,
            studio["period"],
            new_plan_id=studio["bigger"],
            actor=ACTOR,
            at=START + timedelta(days=30),
        )
    change_plan(
        memory_store,
        studio["period"],
        new_plan_id=studio["bigger"],
        actor=ACTOR,
        at=START + timedelta(days=10),
    )
    with pytest.raises(ConflictError):
        change_plan(
            memory_store,
            studio["period"],
            new_plan_id=studio["plan"],
            actor=ACTOR,
            at=START + timedelta(days=5),
        )


def test_cancel_refund_reduced_by_excess_consumption(
    memory_store: Store, studio: dict[str, int]
) -> None:
    consume_allowance(
        memory_store,
        period_id=studio["period"],
        allowance="wheel_minutes",
        amount=540,
        source_type="booking",
        source_id=1,
        actor=ACTOR,
    )
    cancelled = cancel_period(
        memory_store,
        studio["period"],
        reason="moving away",
        actor=ACTOR,
        at=START + timedelta(days=15),
    )
    assert cancelled.status == "cancelled"
    # Prorated 4500 minus excess (90% consumed vs 50% elapsed = 40% of 9000).
    assert member_balance_cents(memory_store, studio["member"]) == 9000 - 900
    assert applicable_period(memory_store, studio["member"], START + timedelta(days=16)) is None
    with pytest.raises(StateTransitionError):
        cancel_period(
            memory_store,
            studio["period"],
            reason="again",
            actor=ACTOR,
            at=START + timedelta(days=16),
        )


def test_cancel_before_start_refunds_in_full(memory_store: Store, studio: dict[str, int]) -> None:
    cancel_period(
        memory_store,
        studio["period"],
        reason="changed mind",
        actor=ACTOR,
        at=START - timedelta(days=1),
    )
    assert member_balance_cents(memory_store, studio["member"]) == 0


def test_cancel_refund_floored_at_zero(memory_store: Store, studio: dict[str, int]) -> None:
    consume_allowance(
        memory_store,
        period_id=studio["period"],
        allowance="wheel_minutes",
        amount=600,
        source_type="booking",
        source_id=1,
        actor=ACTOR,
    )
    cancel_period(
        memory_store,
        studio["period"],
        reason="used it all",
        actor=ACTOR,
        at=START + timedelta(days=29),
    )
    assert member_balance_cents(memory_store, studio["member"]) == 9000


def test_cancel_expired_period_refused(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(StateTransitionError):
        cancel_period(
            memory_store,
            studio["period"],
            reason="too late",
            actor=ACTOR,
            at=START + timedelta(days=30),
        )
    with pytest.raises(ValidationError):
        cancel_period(memory_store, studio["period"], reason=" ", actor=ACTOR, at=START)
