"""Regression tests for the memberships audit findings H1 and H2."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kilnkeeper.bookings import cancel_booking, complete_booking, create_booking
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.load_items import add_piece_to_load
from kilnkeeper.loads import cancel_load, plan_load
from kilnkeeper.members import create_member
from kilnkeeper.membership_changes import cancel_period, change_plan, freeze_period
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import get_period, sell_period
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.programs import create_program
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "front-desk"
UTC = timezone.utc
START = datetime(2027, 3, 1, 9, tzinfo=UTC)


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2027, 3, day, hour, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 1", actor=ACTOR, hourly_rate_cents=600
    )
    plan = create_plan(
        memory_store,
        name="Monthly Maker",
        price_cents=3000,
        period_days=30,
        included_wheel_minutes=600,
        included_firing_units=3,
        max_freeze_days=14,
        actor=ACTOR,
    )
    other = create_plan(
        memory_store,
        name="Studio Pro",
        price_cents=6000,
        period_days=30,
        included_wheel_minutes=1200,
        included_firing_units=6,
        max_freeze_days=14,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START
    )
    return {
        "member": member.id,
        "wheel": wheel.id,
        "plan": plan.id,
        "other": other.id,
        "period": period.id,
    }


def covered_booking(store: Store, studio: dict[str, int]) -> int:
    booking = create_booking(
        store,
        member_id=studio["member"],
        resource_id=studio["wheel"],
        window=Window(at(10, 10), at(10, 12)),
        actor=ACTOR,
        now=START,
    )
    assert booking.price_cents == 0  # fully covered by allowance
    return booking.id


def test_cancel_refused_with_future_covered_booking(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking_id = covered_booking(memory_store, studio)
    with pytest.raises(ConflictError) as caught:
        cancel_period(memory_store, studio["period"], reason="leaving", actor=ACTOR, at=at(3))
    assert caught.value.details["booking_ids"] == [booking_id]
    assert get_period(memory_store, studio["period"]).status == "active"
    # Once the covered booking is cancelled, the period can cancel.
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=at(3))
    cancelled = cancel_period(
        memory_store, studio["period"], reason="leaving", actor=ACTOR, at=at(3)
    )
    assert cancelled.status == "cancelled"


def test_change_plan_refused_with_future_covered_booking(
    memory_store: Store, studio: dict[str, int]
) -> None:
    covered_booking(memory_store, studio)
    with pytest.raises(ConflictError):
        change_plan(
            memory_store,
            studio["period"],
            new_plan_id=studio["other"],
            actor=ACTOR,
            at=at(3),
        )


def test_cancel_refused_with_future_covered_load_item(
    memory_store: Store, studio: dict[str, int]
) -> None:
    kiln = create_resource(
        memory_store, kind="kiln", name="Big Kiln", actor=ACTOR, capacity=12, max_temp_c=1300
    )
    program = create_program(
        memory_store,
        name="Bisque 04",
        kind="bisque",
        target_temp_c=1060,
        ramp_c_per_hour=200,
        hold_minutes=10,
        cool_minutes=120,
        fee_per_unit_cents=250,
        actor=ACTOR,
    )
    piece = create_piece(
        memory_store,
        member_id=studio["member"],
        title="Mug",
        clay_body="stoneware",
        weight_grams=400,
        shelf_units=2,
        actor=ACTOR,
    )
    transition_piece(memory_store, piece.id, "drying", actor=ACTOR)
    transition_piece(memory_store, piece.id, "trimmed", actor=ACTOR)
    load = plan_load(
        memory_store,
        kiln_resource_id=kiln.id,
        program_id=program.id,
        window=Window(at(10, 8), at(11, 8)),
        actor=ACTOR,
    )
    item = add_piece_to_load(memory_store, load.id, piece.id, actor=ACTOR)
    assert item.fee_cents == 0  # covered by firing units
    with pytest.raises(ConflictError) as caught:
        cancel_period(memory_store, studio["period"], reason="leaving", actor=ACTOR, at=at(3))
    assert caught.value.details["load_item_ids"] == [item.id]
    cancel_load(memory_store, load.id, actor=ACTOR)
    assert (
        cancel_period(
            memory_store, studio["period"], reason="leaving", actor=ACTOR, at=at(3)
        ).status
        == "cancelled"
    )


def test_freeze_in_the_past_refused(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        freeze_period(
            memory_store,
            studio["period"],
            Window(at(5), at(15)),
            reason="holiday",
            actor=ACTOR,
            at=at(20),
        )
    # The period end must not have moved.
    assert get_period(memory_store, studio["period"]).window.end == at(31)


def test_freeze_starting_exactly_now_allowed(memory_store: Store, studio: dict[str, int]) -> None:
    freeze = freeze_period(
        memory_store,
        studio["period"],
        Window(at(10), at(17)),
        reason="holiday",
        actor=ACTOR,
        at=at(10),
    )
    assert freeze.window.start == at(10)
    # Seven frozen days extend the period end by seven days.
    assert get_period(memory_store, studio["period"]).window.end.day == 7


def test_freeze_over_completed_covered_booking_refused(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking_id = covered_booking(memory_store, studio)
    complete_booking(memory_store, booking_id, actor=ACTOR, now=at(10, 12))
    with pytest.raises(ConflictError) as caught:
        freeze_period(
            memory_store,
            studio["period"],
            Window(at(9), at(16)),
            reason="holiday",
            actor=ACTOR,
            at=at(3),
        )
    assert caught.value.details["booking_ids"] == [booking_id]


def test_cancel_releases_promo_usage(memory_store: Store) -> None:
    from kilnkeeper.promo_applications import list_applications
    from kilnkeeper.promos import create_rule

    member = create_member(memory_store, name="Bea", email="bea@example.org", actor=ACTOR)
    plan = create_plan(memory_store, name="Basic", price_cents=3000, period_days=30, actor=ACTOR)
    create_rule(
        memory_store,
        name="Once",
        actor=ACTOR,
        code="ONCE10",
        percent=10,
        scope="membership",
        usage_limit=1,
    )
    period = sell_period(
        memory_store,
        member_id=member.id,
        plan_id=plan.id,
        actor=ACTOR,
        starts_at=START,
        promo_codes=["ONCE10"],
    )
    cancel_period(memory_store, period.id, reason="leaving", actor=ACTOR, at=at(3))
    applications = list_applications(
        memory_store, source_type="membership_period", source_id=period.id
    )
    assert [app.status for app in applications] == ["released"]
    again = sell_period(
        memory_store,
        member_id=member.id,
        plan_id=plan.id,
        actor=ACTOR,
        starts_at=at(4),
        promo_codes=["ONCE10"],
    )
    assert again.promo_discount_cents == 300
