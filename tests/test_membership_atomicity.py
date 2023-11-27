"""Failure injection: multi-row membership writes roll back whole."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

import kilnkeeper.bookings as bookings_module
import kilnkeeper.memberships as memberships_module
from kilnkeeper.bookings import create_booking, list_bookings
from kilnkeeper.members import create_member
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import list_periods, sell_period
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "front-desk"
UTC = timezone.utc
START = datetime(2027, 3, 1, 9, tzinfo=UTC)


def _boom(*args: object, **kwargs: object) -> object:
    raise RuntimeError("injected failure")


def test_failed_plan_fee_charge_rolls_back_sale(
    memory_store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    plan = create_plan(
        memory_store,
        name="Monthly",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=600,
        actor=ACTOR,
    )
    monkeypatch.setattr(memberships_module, "create_charge", _boom)
    with pytest.raises(RuntimeError):
        sell_period(
            memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START
        )
    assert list_periods(memory_store, member_id=member.id) == []
    assert memory_store.scalar("SELECT COUNT(*) FROM allowance_events") == 0
    assert memory_store.scalar("SELECT COUNT(*) FROM charges") == 0


def test_failed_allowance_consumption_rolls_back_booking(
    memory_store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 1", actor=ACTOR, hourly_rate_cents=600
    )
    plan = create_plan(
        memory_store,
        name="Monthly",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=600,
        actor=ACTOR,
    )
    sell_period(memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START)
    monkeypatch.setattr(bookings_module, "consume_allowance", _boom)
    with pytest.raises(RuntimeError):
        create_booking(
            memory_store,
            member_id=member.id,
            resource_id=wheel.id,
            window=Window(
                datetime(2027, 3, 2, 10, tzinfo=UTC), datetime(2027, 3, 2, 12, tzinfo=UTC)
            ),
            actor=ACTOR,
            now=datetime(2027, 2, 20, 9, tzinfo=UTC),
        )
    assert list_bookings(memory_store, member_id=member.id) == []
    # Only the membership fee charge exists; no booking charge leaked.
    assert memory_store.scalar("SELECT COUNT(*) FROM charges") == 1
