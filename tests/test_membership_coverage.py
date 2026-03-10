"""Membership coverage of wheel bookings: full, partial, frozen, future."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.allowance import allowance_balance
from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.bookings import cancel_booking, complete_booking, create_booking
from kilnkeeper.members import create_member
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import renew_period, sell_period
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "front-desk"
UTC = timezone.utc
NOW = datetime(2027, 2, 20, 9, tzinfo=UTC)
START = datetime(2027, 3, 1, 9, tzinfo=UTC)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, day, hour, minute, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 1", actor=ACTOR, hourly_rate_cents=600
    )
    table = create_resource(
        memory_store, kind="table", name="Table 1", actor=ACTOR, hourly_rate_cents=300
    )
    plan = create_plan(
        memory_store,
        name="Monthly Maker",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=90,
        included_firing_units=3,
        max_freeze_days=14,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START
    )
    return {
        "member": member.id,
        "wheel": wheel.id,
        "table": table.id,
        "plan": plan.id,
        "period": period.id,
    }


def book(store: Store, ids: dict[str, int], window: Window, resource: str = "wheel") -> object:
    return create_booking(
        store,
        member_id=ids["member"],
        resource_id=ids[resource],
        window=window,
        actor=ACTOR,
        now=NOW,
    )


def test_partial_coverage_charges_only_remainder(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = book(memory_store, studio, Window(at(2, 10), at(2, 12)))  # 120 min, 90 covered
    assert booking.gross_price_cents == 1200  # type: ignore[attr-defined]
    assert booking.covered_minutes == 90  # type: ignore[attr-defined]
    assert booking.price_cents == 300  # type: ignore[attr-defined]  # 30 min at 600/h
    assert booking.membership_period_id == studio["period"]  # type: ignore[attr-defined]
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 0
    charges = list_charges(memory_store, member_id=studio["member"])
    assert [(c.kind, c.amount_cents) for c in charges] == [
        ("membership", 9000),
        ("booking", 300),
    ]


def test_full_coverage_raises_no_booking_charge(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = book(memory_store, studio, Window(at(2, 10), at(2, 11, 30)))  # exactly 90 min
    assert booking.price_cents == 0  # type: ignore[attr-defined]
    assert booking.covered_minutes == 90  # type: ignore[attr-defined]
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 0
    assert member_balance_cents(memory_store, studio["member"]) == 9000
    # Allowance exhausted: the next booking pays in full.
    second = book(memory_store, studio, Window(at(3, 10), at(3, 11)))
    assert second.covered_minutes == 0  # type: ignore[attr-defined]
    assert second.price_cents == 600  # type: ignore[attr-defined]
    assert second.membership_period_id is None  # type: ignore[attr-defined]


def test_booking_before_period_start_not_covered(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = create_booking(
        memory_store,
        member_id=studio["member"],
        resource_id=studio["wheel"],
        window=Window(datetime(2027, 2, 25, 10, tzinfo=UTC), datetime(2027, 2, 25, 12, tzinfo=UTC)),
        actor=ACTOR,
        now=NOW,
    )
    assert booking.covered_minutes == 0
    assert booking.price_cents == 1200


def test_booking_in_next_period_covered_by_next_period(
    memory_store: Store, studio: dict[str, int]
) -> None:
    renewed = renew_period(memory_store, member_id=studio["member"], actor=ACTOR)
    booking = book(
        memory_store,
        studio,
        Window(START + timedelta(days=31, hours=1), START + timedelta(days=31, hours=2)),
    )
    assert booking.membership_period_id == renewed.id  # type: ignore[attr-defined]
    assert booking.covered_minutes == 60  # type: ignore[attr-defined]
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 90
    assert allowance_balance(memory_store, renewed.id, "wheel_minutes") == 30


def test_table_booking_does_not_draw_wheel_minutes(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = book(memory_store, studio, Window(at(2, 10), at(2, 12)), resource="table")
    assert booking.covered_minutes == 0  # type: ignore[attr-defined]
    assert booking.price_cents == 600  # type: ignore[attr-defined]
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 90


def test_early_cancel_releases_minutes_and_voids_net_charge(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = book(memory_store, studio, Window(at(10, 10), at(10, 12)))
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 0
    cancelled = cancel_booking(memory_store, booking.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert cancelled.cancellation_fee_cents == 0
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 90
    assert member_balance_cents(memory_store, studio["member"]) == 9000


def test_cancel_exactly_24h_before_is_early(memory_store: Store, studio: dict[str, int]) -> None:
    booking = book(memory_store, studio, Window(at(10, 10), at(10, 12)))
    cancel_booking(
        memory_store,
        booking.id,
        actor=ACTOR,
        now=at(10, 10) - timedelta(hours=24),  # type: ignore[attr-defined]
    )
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 90


def test_late_cancel_forfeits_minutes_fee_on_net(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = book(memory_store, studio, Window(at(10, 10), at(10, 12)))  # net 300
    cancelled = cancel_booking(
        memory_store,
        booking.id,
        actor=ACTOR,
        now=at(10, 10) - timedelta(hours=2),  # type: ignore[attr-defined]
    )
    assert cancelled.cancellation_fee_cents == 150
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 0
    assert member_balance_cents(memory_store, studio["member"]) == 9000 + 150


def test_fully_covered_late_cancel_costs_no_money(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking = book(memory_store, studio, Window(at(10, 10), at(10, 11, 30)))
    cancelled = cancel_booking(
        memory_store,
        booking.id,
        actor=ACTOR,
        now=at(10, 10) - timedelta(hours=1),  # type: ignore[attr-defined]
    )
    assert cancelled.cancellation_fee_cents == 0
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 0
    assert member_balance_cents(memory_store, studio["member"]) == 9000


def test_no_show_forfeits_minutes(memory_store: Store, studio: dict[str, int]) -> None:
    booking = book(memory_store, studio, Window(at(10, 10), at(10, 11, 30)))
    complete_booking(memory_store, booking.id, actor=ACTOR, no_show=True, now=at(10, 10))  # type: ignore[attr-defined]
    assert allowance_balance(memory_store, studio["period"], "wheel_minutes") == 0
