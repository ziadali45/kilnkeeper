"""Payment plans: schedule, allocation, late fees, default, cancel."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from kilnkeeper.billing import create_charge, member_balance_cents
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.payment_plan_model import (
    plan_instalments,
    plan_summary,
    schedule_amounts,
    schedule_dates,
)
from kilnkeeper.payment_plan_sweep import (
    cancel_plan,
    sweep_payment_plans,
    waive_late_fee,
)
from kilnkeeper.payment_plans import create_plan, pay_plan
from kilnkeeper.store import Store

NOW = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)


def _member_with_balance(store: Store, cents: int = 10001) -> int:
    member_id = create_member(store, name="Ada", email="ada@example.org", actor="desk").id
    create_charge(
        store,
        member_id=member_id,
        kind="manual",
        amount_cents=cents,
        description="Studio balance",
        actor="desk",
    )
    return member_id


def test_schedule_arithmetic_exact() -> None:
    assert schedule_amounts(10001, 4) == [2500, 2500, 2500, 2501]
    assert schedule_dates(date(2027, 1, 31), 3, "monthly") == [
        date(2027, 1, 31),
        date(2027, 2, 28),
        date(2027, 3, 31),
    ]
    assert schedule_dates(date(2027, 1, 1), 3, "fortnightly") == [
        date(2027, 1, 1),
        date(2027, 1, 15),
        date(2027, 1, 29),
    ]
    with pytest.raises(ValidationError):
        schedule_amounts(3, 4)


def test_create_plan_schedules_balance_exactly(store: Store) -> None:
    member_id = _member_with_balance(store)
    plan = create_plan(
        store,
        member_id=member_id,
        instalment_count=4,
        interval="monthly",
        first_due_on="2027-02-01",
        actor="desk",
        now=NOW,
    )
    instalments = plan_instalments(store, plan.id)
    assert [i.amount_cents for i in instalments] == [2500, 2500, 2500, 2501]
    summary = plan_summary(store, plan.id, as_of=date(2027, 1, 1))
    assert summary["outstanding_cents"] == 10001
    assert summary["next_due_on"] == "2027-02-01"
    with pytest.raises(ConflictError):
        create_plan(
            store,
            member_id=member_id,
            instalment_count=2,
            interval="weekly",
            first_due_on="2027-01-08",
            actor="desk",
            now=NOW,
        )


def test_down_payment_and_oldest_first_allocation(store: Store) -> None:
    member_id = _member_with_balance(store, 10000)
    plan = create_plan(
        store,
        member_id=member_id,
        instalment_count=3,
        interval="weekly",
        first_due_on="2027-01-08",
        actor="desk",
        down_payment_cents=1000,
        now=NOW,
    )
    assert member_balance_cents(store, member_id) == 9000
    result = pay_plan(store, plan.id, amount_cents=3500, actor="desk", now=NOW)
    allocations = result["allocations"]
    assert isinstance(allocations, list)
    assert [a["amount_cents"] for a in allocations] == [3000, 500]
    instalments = plan_instalments(store, plan.id)
    assert instalments[0].status(date(2027, 1, 1)) == "paid"
    assert instalments[2].paid_cents == 500
    pay_plan(store, plan.id, amount_cents=5500, actor="desk", now=NOW)
    summary = plan_summary(store, plan.id, as_of=date(2027, 1, 1))
    assert summary["status"] == "completed"
    assert member_balance_cents(store, member_id) == 0


def test_sweep_fees_default_and_waive(store: Store) -> None:
    member_id = _member_with_balance(store, 10000)
    plan = create_plan(
        store,
        member_id=member_id,
        instalment_count=2,
        interval="weekly",
        first_due_on="2027-01-08",
        actor="desk",
        grace_days=3,
        late_fee_percent=10,
        late_fee_cap_cents=400,
        now=NOW,
    )
    later = datetime(2027, 1, 20, 9, 0, tzinfo=UTC)
    report = sweep_payment_plans(store, actor="desk", now=later)
    assert report["fees_assessed"] == 2
    assert report["fee_cents_total"] == 800
    assert report["defaulted_plan_ids"] == [plan.id]
    again = sweep_payment_plans(store, actor="desk", now=later)
    assert again["fees_assessed"] == 0
    instalment = plan_instalments(store, plan.id)[0]
    waived = waive_late_fee(store, instalment.id, actor="desk", reason="Goodwill", now=later)
    assert waived.late_fee_waived
    assert member_balance_cents(store, member_id) == 10400
    cancelled = cancel_plan(store, plan.id, actor="desk", reason="Left studio", now=later)
    assert cancelled.status == "cancelled"
