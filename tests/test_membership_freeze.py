"""Freezes: extension, caps, covered-booking refusal, early lift."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.bookings import create_booking
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.membership_changes import freeze_period, unfreeze_period
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import (
    applicable_period,
    get_period,
    membership_status,
    renew_period,
    sell_period,
)
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "front-desk"
UTC = timezone.utc
START = datetime(2027, 3, 1, 9, tzinfo=UTC)
NOW = datetime(2027, 2, 20, 9, tzinfo=UTC)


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
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=600,
        included_firing_units=10,
        max_freeze_days=14,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START
    )
    return {"member": member.id, "wheel": wheel.id, "plan": plan.id, "period": period.id}


def test_freeze_extends_end_and_blocks_coverage(
    memory_store: Store, studio: dict[str, int]
) -> None:
    freeze = freeze_period(
        memory_store, studio["period"], Window(at(10), at(17)), reason="travel", actor=ACTOR
    )
    period = get_period(memory_store, studio["period"])
    assert period.window.end == START + timedelta(days=37)
    assert applicable_period(memory_store, studio["member"], at(12)) is None
    assert applicable_period(memory_store, studio["member"], at(20)) is not None
    status = membership_status(memory_store, studio["member"], at=at(12))
    assert status["frozen"] is True
    booking = create_booking(
        memory_store,
        member_id=studio["member"],
        resource_id=studio["wheel"],
        window=Window(at(12, 10), at(12, 12)),
        actor=ACTOR,
        now=NOW,
    )
    assert booking.covered_minutes == 0
    assert booking.price_cents == 1200
    assert freeze.reason == "travel"


def test_freeze_cap_and_overlap_and_bounds(memory_store: Store, studio: dict[str, int]) -> None:
    freeze_period(memory_store, studio["period"], Window(at(5), at(15)), reason="a", actor=ACTOR)
    with pytest.raises(ConflictError):
        freeze_period(
            memory_store, studio["period"], Window(at(14), at(16)), reason="b", actor=ACTOR
        )
    # Exactly at the 14-day cap is allowed (10 + 4).
    freeze_period(memory_store, studio["period"], Window(at(20), at(24)), reason="c", actor=ACTOR)
    with pytest.raises(ConflictError):
        freeze_period(
            memory_store, studio["period"], Window(at(25), at(26)), reason="d", actor=ACTOR
        )
    with pytest.raises(ValidationError):
        freeze_period(
            memory_store,
            studio["period"],
            Window(at(1) - timedelta(days=1), at(2)),
            reason="e",
            actor=ACTOR,
        )
    with pytest.raises(ValidationError):
        freeze_period(memory_store, studio["period"], Window(at(6), at(7)), reason=" ", actor=ACTOR)


def test_freeze_refused_over_covered_booking(memory_store: Store, studio: dict[str, int]) -> None:
    booking = create_booking(
        memory_store,
        member_id=studio["member"],
        resource_id=studio["wheel"],
        window=Window(at(12, 10), at(12, 12)),
        actor=ACTOR,
        now=NOW,
    )
    assert booking.covered_minutes == 120
    with pytest.raises(ConflictError) as caught:
        freeze_period(
            memory_store, studio["period"], Window(at(10), at(17)), reason="travel", actor=ACTOR
        )
    assert caught.value.details["booking_ids"] == [booking.id]


def test_freeze_extension_collides_with_next_period(
    memory_store: Store, studio: dict[str, int]
) -> None:
    renew_period(memory_store, member_id=studio["member"], actor=ACTOR)
    with pytest.raises(ConflictError):
        freeze_period(
            memory_store, studio["period"], Window(at(10), at(12)), reason="travel", actor=ACTOR
        )


def test_unfreeze_early_retruncates_end(memory_store: Store, studio: dict[str, int]) -> None:
    freeze_period(
        memory_store, studio["period"], Window(at(10), at(24)), reason="travel", actor=ACTOR
    )
    assert get_period(memory_store, studio["period"]).window.end == START + timedelta(days=44)
    lifted = unfreeze_period(memory_store, studio["period"], actor=ACTOR, at=at(17))
    assert lifted.lifted_at == "2027-03-17T09:00:00Z"
    # 7 of the 14 frozen days were used, so the end keeps a 7-day extension.
    assert get_period(memory_store, studio["period"]).window.end == START + timedelta(days=37)
    assert applicable_period(memory_store, studio["member"], at(18)) is not None
    with pytest.raises(StateTransitionError):
        unfreeze_period(memory_store, studio["period"], actor=ACTOR, at=at(18))


def test_unfreeze_future_freeze_cancels_it(memory_store: Store, studio: dict[str, int]) -> None:
    freeze_period(
        memory_store, studio["period"], Window(at(20), at(27)), reason="later", actor=ACTOR
    )
    unfreeze_period(memory_store, studio["period"], actor=ACTOR, at=at(5))
    assert get_period(memory_store, studio["period"]).window.end == START + timedelta(days=30)
    assert applicable_period(memory_store, studio["member"], at(22)) is not None
    # The freed freeze allowance can be spent again.
    freeze_period(
        memory_store, studio["period"], Window(at(20), at(27)), reason="again", actor=ACTOR
    )
