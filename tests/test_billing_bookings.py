from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.bookings import cancel_booking, create_booking
from kilnkeeper.members import create_member
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "front-desk"
UTC = timezone.utc
NOW = datetime(2026, 3, 1, 9, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> tuple[int, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 1", actor=ACTOR, hourly_rate_cents=600
    )
    return member.id, wheel.id


def book(store: Store, studio: tuple[int, int], day: int) -> int:
    member_id, wheel_id = studio
    booking = create_booking(
        store,
        member_id=member_id,
        resource_id=wheel_id,
        window=Window(
            datetime(2026, 3, day, 10, tzinfo=UTC), datetime(2026, 3, day, 12, tzinfo=UTC)
        ),
        actor=ACTOR,
        now=NOW,
    )
    return booking.id


def test_booking_raises_charge(memory_store: Store, studio: tuple[int, int]) -> None:
    book(memory_store, studio, 5)
    assert member_balance_cents(memory_store, studio[0]) == 1200
    charges = list_charges(memory_store, member_id=studio[0])
    assert [(c.kind, c.amount_cents, c.source_type) for c in charges] == [
        ("booking", 1200, "booking")
    ]


def test_early_cancel_voids_charge(memory_store: Store, studio: tuple[int, int]) -> None:
    booking_id = book(memory_store, studio, 5)
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    assert member_balance_cents(memory_store, studio[0]) == 0
    assert list_charges(memory_store, member_id=studio[0]) == []


def test_late_cancel_replaces_charge_with_fee(memory_store: Store, studio: tuple[int, int]) -> None:
    booking_id = book(memory_store, studio, 2)
    cancel_booking(
        memory_store,
        booking_id,
        actor=ACTOR,
        now=datetime(2026, 3, 2, 10, tzinfo=UTC) - timedelta(hours=2),
    )
    assert member_balance_cents(memory_store, studio[0]) == 600
    charges = list_charges(memory_store, member_id=studio[0])
    assert [(c.kind, c.amount_cents) for c in charges] == [("cancellation", 600)]


def test_free_booking_raises_no_charge(memory_store: Store, studio: tuple[int, int]) -> None:
    shelf = create_resource(memory_store, kind="shelf", name="Shelf A", actor=ACTOR, capacity=4)
    create_booking(
        memory_store,
        member_id=studio[0],
        resource_id=shelf.id,
        window=Window(datetime(2026, 3, 5, 10, tzinfo=UTC), datetime(2026, 3, 6, 10, tzinfo=UTC)),
        actor=ACTOR,
        now=NOW,
    )
    assert member_balance_cents(memory_store, studio[0]) == 0
    assert list_charges(memory_store, member_id=studio[0]) == []
