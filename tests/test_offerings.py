from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from kilnkeeper.bookings import create_booking
from kilnkeeper.courses import create_course, retire_course, update_course_terms
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.instructors import create_instructor
from kilnkeeper.members import create_member
from kilnkeeper.offerings import (
    get_offering,
    list_sessions,
    schedule_offering,
    schedule_weekly_offering,
)
from kilnkeeper.resources import add_maintenance, create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "desk"
NOW = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
FIRST = datetime(2027, 1, 5, 18, 0, tzinfo=UTC)


def seed(store: Store) -> tuple[int, int, int, list[int]]:
    course = create_course(
        store,
        title="Intro to Wheel",
        actor=ACTOR,
        session_count=2,
        session_minutes=120,
        capacity=2,
        fee_cents=12000,
    )
    instructor = create_instructor(
        store, name="Ada", email="ada@example.org", actor=ACTOR, hourly_pay_cents=4500
    )
    room = create_resource(store, kind="room", name="Studio Room", actor=ACTOR, capacity=1)
    wheels = [
        create_resource(store, kind="wheel", name=f"Wheel {n}", actor=ACTOR).id for n in (1, 2, 3)
    ]
    return course.id, instructor.id, room.id, wheels


def windows() -> list[Window]:
    return [
        Window(FIRST, FIRST + timedelta(hours=2)),
        Window(FIRST + timedelta(weeks=1), FIRST + timedelta(weeks=1, hours=2)),
    ]


def test_schedule_snapshots_terms_and_allocates_first_fit(memory_store: Store) -> None:
    course_id, instructor_id, room_id, wheels = seed(memory_store)
    offering = schedule_offering(
        memory_store,
        course_id=course_id,
        instructor_id=instructor_id,
        room_resource_id=room_id,
        windows=windows(),
        actor=ACTOR,
        wheel_count=2,
        now=NOW,
    )
    assert offering.fee_cents == 12000
    assert offering.instructor_pay_cents_per_session == 9000
    sessions = list_sessions(memory_store, offering.id)
    assert [s.sequence for s in sessions] == [1, 2]
    assert sessions[0].resource_ids == tuple(sorted([room_id, wheels[0], wheels[1]]))
    update_course_terms(memory_store, course_id, actor=ACTOR, fee_cents=99999, title="Renamed")
    kept = get_offering(memory_store, offering.id)
    assert (kept.fee_cents, kept.title) == (12000, "Intro to Wheel")


def test_schedule_conflicts_both_directions(memory_store: Store) -> None:
    course_id, instructor_id, room_id, wheels = seed(memory_store)
    member = create_member(memory_store, name="Bob", email="bob@example.org", actor=ACTOR)
    create_booking(
        memory_store,
        member_id=member.id,
        resource_id=wheels[0],
        window=windows()[0],
        actor=ACTOR,
        now=NOW,
    )
    # Explicit allocation over the booking is refused...
    with pytest.raises(ConflictError):
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=room_id,
            windows=windows(),
            actor=ACTOR,
            resource_ids=[wheels[0]],
            now=NOW,
        )
    # ...while first-fit skips the booked wheel.
    offering = schedule_offering(
        memory_store,
        course_id=course_id,
        instructor_id=instructor_id,
        room_resource_id=room_id,
        windows=windows(),
        actor=ACTOR,
        wheel_count=1,
        now=NOW,
    )
    assert wheels[1] in list_sessions(memory_store, offering.id)[0].resource_ids
    # The held wheel cannot be booked by a member either.
    with pytest.raises(ConflictError):
        create_booking(
            memory_store,
            member_id=member.id,
            resource_id=wheels[1],
            window=windows()[0],
            actor=ACTOR,
            now=NOW,
        )
    # Nor can the instructor teach a second overlapping cohort.
    room2 = create_resource(memory_store, kind="room", name="Room 2", actor=ACTOR)
    with pytest.raises(ConflictError) as caught:
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=room2.id,
            windows=windows(),
            actor=ACTOR,
            now=NOW,
        )
    assert caught.value.details["session_id"] == list_sessions(memory_store, offering.id)[0].id


def test_schedule_refusals(memory_store: Store) -> None:
    course_id, instructor_id, room_id, wheels = seed(memory_store)
    kiln = create_resource(
        memory_store, kind="kiln", name="Kiln 1", actor=ACTOR, capacity=10, max_temp_c=1300
    )
    with pytest.raises(ValidationError):
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=room_id,
            windows=windows(),
            actor=ACTOR,
            resource_ids=[kiln.id],
            now=NOW,
        )
    with pytest.raises(ValidationError):
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=wheels[0],
            windows=windows(),
            actor=ACTOR,
            now=NOW,
        )
    with pytest.raises(ValidationError):
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=room_id,
            windows=[Window(FIRST, FIRST + timedelta(hours=1))],
            actor=ACTOR,
            now=NOW,
        )
    add_maintenance(memory_store, wheels[0], windows()[0], reason="motor", actor=ACTOR)
    with pytest.raises(ConflictError):
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=room_id,
            windows=windows(),
            actor=ACTOR,
            resource_ids=[wheels[0]],
            now=NOW,
        )
    retire_course(memory_store, course_id, actor=ACTOR)
    with pytest.raises(ConflictError):
        schedule_offering(
            memory_store,
            course_id=course_id,
            instructor_id=instructor_id,
            room_resource_id=room_id,
            windows=windows(),
            actor=ACTOR,
            now=NOW,
        )


def test_weekly_scheduling_keeps_local_time_across_dst(memory_store: Store) -> None:
    course_id, instructor_id, room_id, _wheels = seed(memory_store)
    # Europe/Berlin springs forward on 2027-03-28; 18:00 local stays 18:00.
    first = datetime(2027, 3, 23, 18, 0, tzinfo=timezone(timedelta(hours=1)))
    offering = schedule_weekly_offering(
        memory_store,
        course_id=course_id,
        instructor_id=instructor_id,
        room_resource_id=room_id,
        first_start=first,
        timezone_name="Europe/Berlin",
        actor=ACTOR,
        now=NOW,
    )
    sessions = list_sessions(memory_store, offering.id)
    assert sessions[0].window.start == datetime(2027, 3, 23, 17, 0, tzinfo=UTC)
    assert sessions[1].window.start == datetime(2027, 3, 30, 16, 0, tzinfo=UTC)


def test_schedule_sweeps_expired_waitlist_hold(memory_store: Store) -> None:
    course_id, instructor_id, room_id, wheels = seed(memory_store)
    member = create_member(memory_store, name="Bob", email="bob@example.org", actor=ACTOR)
    window = windows()[0]
    memory_store.execute(
        "INSERT INTO waitlist_entries (member_id, resource_id, starts_at, ends_at,"
        " quantity, status, expires_at, offer_expires_at, created_by, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, 1, 'offered', ?, ?, ?, ?, ?)",
        (
            member.id,
            wheels[0],
            window.start.isoformat().replace("+00:00", "Z"),
            window.end.isoformat().replace("+00:00", "Z"),
            window.start.isoformat().replace("+00:00", "Z"),
            "2027-01-01T08:00:00Z",
            ACTOR,
            "2027-01-01T07:00:00Z",
            "2027-01-01T07:00:00Z",
        ),
    )
    offering = schedule_offering(
        memory_store,
        course_id=course_id,
        instructor_id=instructor_id,
        room_resource_id=room_id,
        windows=windows(),
        actor=ACTOR,
        resource_ids=[wheels[0]],
        now=NOW,
    )
    assert wheels[0] in list_sessions(memory_store, offering.id)[0].resource_ids
    row = memory_store.one("SELECT status FROM waitlist_entries")
    assert row is not None and row["status"] == "expired"
