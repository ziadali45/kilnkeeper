from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.bookings import create_booking
from kilnkeeper.courses import update_course_terms
from kilnkeeper.enrolments import enrol, list_enrolments
from kilnkeeper.errors import ConflictError
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.offerings import schedule_offering
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window
from test_offerings import NOW, seed, windows

ACTOR = "desk"


def offering_id(store: Store, *, capacity: int = 2, fee_cents: int = 12000) -> int:
    course_id, instructor_id, room_id, _wheels = seed(store)
    if capacity != 2 or fee_cents != 12000:
        update_course_terms(store, course_id, actor=ACTOR, capacity=capacity, fee_cents=fee_cents)
    offering = schedule_offering(
        store,
        course_id=course_id,
        instructor_id=instructor_id,
        room_resource_id=room_id,
        windows=windows(),
        actor=ACTOR,
        wheel_count=2,
        now=NOW,
    )
    return offering.id


def member(store: Store, name: str) -> int:
    return create_member(store, name=name, email=f"{name.lower()}@example.org", actor=ACTOR).id


def test_enrol_charges_fee_once_and_capacity(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada, bob, cid = (member(memory_store, name) for name in ("Ada", "Bob", "Cid"))
    first = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    assert first.status == "enrolled"
    assert first.fee_charged_cents == 12000
    assert member_balance_cents(memory_store, ada) == 12000
    with pytest.raises(ConflictError):
        enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    enrol(memory_store, offering_id=oid, member_id=bob, actor=ACTOR, now=NOW)
    with pytest.raises(ConflictError) as caught:
        enrol(memory_store, offering_id=oid, member_id=cid, actor=ACTOR, now=NOW)
    assert caught.value.details == {"capacity": 2, "enrolled": 2}
    waiting = enrol(
        memory_store, offering_id=oid, member_id=cid, actor=ACTOR, waitlist=True, now=NOW
    )
    assert waiting.status == "waitlisted"
    assert waiting.fee_charged_cents == 0
    assert member_balance_cents(memory_store, cid) == 0
    assert [e.member_id for e in list_enrolments(memory_store, offering_id=oid)] == [
        ada,
        bob,
        cid,
    ]


def test_enrol_member_states_and_zero_fee(memory_store: Store) -> None:
    oid = offering_id(memory_store, fee_cents=0)
    ada = member(memory_store, "Ada")
    set_member_status(memory_store, ada, "paused", actor=ACTOR)
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    assert enrolled.fee_charged_cents == 0
    assert member_balance_cents(memory_store, ada) == 0
    bob = member(memory_store, "Bob")
    set_member_status(memory_store, bob, "left", actor=ACTOR)
    with pytest.raises(ConflictError):
        enrol(memory_store, offering_id=oid, member_id=bob, actor=ACTOR, now=NOW)


def test_enrol_hands_on_guards_both_directions(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    table = create_resource(memory_store, kind="table", name="Table 1", actor=ACTOR)
    create_booking(
        memory_store,
        member_id=ada,
        resource_id=table.id,
        window=windows()[0],
        actor=ACTOR,
        now=NOW,
    )
    with pytest.raises(ConflictError):
        enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    bob = member(memory_store, "Bob")
    enrol(memory_store, offering_id=oid, member_id=bob, actor=ACTOR, now=NOW)
    with pytest.raises(ConflictError) as caught:
        create_booking(
            memory_store,
            member_id=bob,
            resource_id=table.id,
            window=Window(
                datetime(2027, 1, 5, 19, 0, tzinfo=UTC),
                datetime(2027, 1, 5, 20, 0, tzinfo=UTC),
            ),
            actor=ACTOR,
            now=NOW,
        )
    assert "session_id" in caught.value.details
    # A shelf booking is unattended and stays allowed during class.
    shelf = create_resource(memory_store, kind="shelf", name="Shelf A", actor=ACTOR, capacity=5)
    create_booking(
        memory_store,
        member_id=bob,
        resource_id=shelf.id,
        window=Window(windows()[0].start, windows()[0].start + timedelta(days=7)),
        actor=ACTOR,
        now=NOW,
    )
