from __future__ import annotations

from datetime import timedelta

import pytest

from kilnkeeper.attendance import issue_clay, record_attendance, roster
from kilnkeeper.billing import member_balance_cents
from kilnkeeper.bookings import create_booking
from kilnkeeper.class_pay import instructor_statement, pay_instructor, void_instructor_payment
from kilnkeeper.class_sessions import (
    add_makeup_session,
    cancel_offering,
    cancel_session,
    complete_session,
    move_session,
)
from kilnkeeper.courses import create_course
from kilnkeeper.enrolments import enrol, get_enrolment
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.instructors import create_instructor
from kilnkeeper.materials import create_material, record_purchase, stock_balance_mg
from kilnkeeper.offerings import get_offering, list_sessions, schedule_offering
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window
from test_enrolments import member, offering_id
from test_offerings import FIRST, NOW, windows

ACTOR = "desk"


def test_session_lifecycle_completion_and_capacity_release(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    sessions = list_sessions(memory_store, oid)
    wheel_id = sessions[0].resource_ids[1]
    cancel_session(memory_store, sessions[0].id, actor=ACTOR, reason="kiln vent repair")
    # Cancelled session holds no capacity: the wheel is bookable again.
    create_booking(
        memory_store,
        member_id=ada,
        resource_id=wheel_id,
        window=windows()[0],
        actor=ACTOR,
        now=NOW,
    )
    with pytest.raises(StateTransitionError):
        complete_session(memory_store, sessions[0].id, actor=ACTOR, now=windows()[0].end)
    with pytest.raises(ConflictError):
        complete_session(memory_store, sessions[1].id, actor=ACTOR, now=NOW)
    complete_session(memory_store, sessions[1].id, actor=ACTOR, now=windows()[1].end)
    assert get_offering(memory_store, oid).status == "completed"
    assert get_enrolment(memory_store, enrolled.id).status == "completed"


def test_makeup_move_and_cancel_refund(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    sessions = list_sessions(memory_store, oid)
    cancel_session(memory_store, sessions[0].id, actor=ACTOR, reason="snow day", refund=True)
    assert member_balance_cents(memory_store, ada) == 6000
    makeup_window = Window(
        windows()[1].start + timedelta(days=2), windows()[1].end + timedelta(days=2)
    )
    makeup = add_makeup_session(memory_store, oid, makeup_window, actor=ACTOR, now=NOW)
    assert makeup.is_makeup and makeup.sequence == 3
    moved_window = Window(
        windows()[1].start + timedelta(days=1), windows()[1].end + timedelta(days=1)
    )
    moved = move_session(memory_store, sessions[1].id, moved_window, actor=ACTOR, now=NOW)
    assert moved.window == moved_window
    with pytest.raises(ConflictError):
        move_session(memory_store, makeup.id, moved_window, actor=ACTOR, now=NOW)
    with pytest.raises(ValidationError):
        move_session(
            memory_store,
            makeup.id,
            Window(makeup_window.start, makeup_window.start + timedelta(hours=1)),
            actor=ACTOR,
            now=NOW,
        )


def test_offering_cancel_refunds_and_clears_waitlist(memory_store: Store) -> None:
    oid = offering_id(memory_store, capacity=1)
    ada, bob = member(memory_store, "Ada"), member(memory_store, "Bob")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    waiting = enrol(
        memory_store, offering_id=oid, member_id=bob, actor=ACTOR, waitlist=True, now=NOW
    )
    cancelled = cancel_offering(memory_store, oid, actor=ACTOR, reason="instructor ill")
    assert cancelled.status == "cancelled"
    assert member_balance_cents(memory_store, ada) == 0
    assert get_enrolment(memory_store, enrolled.id).status == "withdrawn"
    assert get_enrolment(memory_store, waiting.id).status == "withdrawn"
    assert all(s.status == "cancelled" for s in list_sessions(memory_store, oid))


def test_attendance_roster_and_clay(memory_store: Store) -> None:
    clay = create_material(memory_store, name="Stoneware", actor=ACTOR)
    record_purchase(memory_store, clay.id, amount_mg=20_000_000, total_cost_cents=4000, actor=ACTOR)
    course = create_course(
        memory_store,
        title="Intro",
        actor=ACTOR,
        session_count=2,
        session_minutes=120,
        capacity=2,
        fee_cents=12000,
        clay_grams_included=5000,
        clay_material_id=clay.id,
    )
    instructor = create_instructor(
        memory_store, name="Ada", email="ada@example.org", actor=ACTOR, hourly_pay_cents=4500
    )
    room = create_resource(memory_store, kind="room", name="Room", actor=ACTOR)
    offering = schedule_offering(
        memory_store,
        course_id=course.id,
        instructor_id=instructor.id,
        room_resource_id=room.id,
        windows=windows(),
        actor=ACTOR,
        now=NOW,
    )
    bob = member(memory_store, "Bob")
    enrolled = enrol(memory_store, offering_id=offering.id, member_id=bob, actor=ACTOR, now=NOW)
    session = list_sessions(memory_store, offering.id)[0]
    record_attendance(
        memory_store,
        session_id=session.id,
        enrolment_id=enrolled.id,
        mark="late",
        actor=ACTOR,
        now=FIRST,
    )
    again = record_attendance(
        memory_store,
        session_id=session.id,
        enrolment_id=enrolled.id,
        mark="late",
        actor=ACTOR,
        now=FIRST,
    )
    assert again["mark"] == "late"
    with pytest.raises(ConflictError):
        record_attendance(
            memory_store,
            session_id=session.id,
            enrolment_id=enrolled.id,
            mark="absent",
            actor=ACTOR,
        )
    board = roster(memory_store, offering.id)
    assert board["enrolled"] == 1
    students = board["students"]
    assert isinstance(students, list)
    assert students[0]["attendance"]["late"] == 1
    issued = issue_clay(
        memory_store, enrolment_id=enrolled.id, grams=2000, actor=ACTOR, session_id=session.id
    )
    assert issued["issued_grams"] == 2000
    assert stock_balance_mg(memory_store, clay.id) == 18_000_000
    with pytest.raises(ConflictError) as caught:
        issue_clay(memory_store, enrolment_id=enrolled.id, grams=3001, actor=ACTOR)
    assert caught.value.details["included_grams"] == 5000
    assert stock_balance_mg(memory_store, clay.id) == 18_000_000


def test_instructor_pay_once_and_statement(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    sessions = list_sessions(memory_store, oid)
    with pytest.raises(ConflictError):
        pay_instructor(memory_store, session_id=sessions[0].id, actor=ACTOR)
    complete_session(memory_store, sessions[0].id, actor=ACTOR, now=windows()[0].end)
    payment = pay_instructor(memory_store, session_id=sessions[0].id, actor=ACTOR)
    assert payment.amount_cents == 9000
    retry = pay_instructor(memory_store, session_id=sessions[0].id, actor=ACTOR)
    assert retry.id == payment.id
    with pytest.raises(ConflictError):
        pay_instructor(memory_store, session_id=sessions[0].id, actor=ACTOR, amount_cents=1)
    cancel_session(memory_store, sessions[1].id, actor=ACTOR, reason="snow")
    with pytest.raises(ConflictError):
        pay_instructor(memory_store, session_id=sessions[1].id, actor=ACTOR)
    late = pay_instructor(memory_store, session_id=sessions[1].id, actor=ACTOR, pay_cancelled=True)
    void_instructor_payment(memory_store, late.id, actor=ACTOR, reason="paid in error")
    statement = instructor_statement(memory_store, get_offering(memory_store, oid).instructor_id)
    assert statement["sessions_taught"] == 1
    assert statement["paid_cents"] == 9000
    assert statement["unpaid_cents"] == 0


def test_cancel_offering_after_partial_refund(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    sessions = list_sessions(memory_store, oid)
    cancel_session(memory_store, sessions[0].id, actor=ACTOR, reason="snow", refund=True)
    assert member_balance_cents(memory_store, ada) == 6000
    cancel_offering(memory_store, oid, actor=ACTOR, reason="studio closed")
    assert member_balance_cents(memory_store, ada) == 0
    assert get_enrolment(memory_store, enrolled.id).refund_cents == 12000
    with pytest.raises(ConflictError):
        cancel_offering(memory_store, oid, actor=ACTOR, reason="again")


def test_attendance_and_clay_guards(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    sessions = list_sessions(memory_store, oid)
    with pytest.raises(ValidationError):
        record_attendance(
            memory_store,
            session_id=sessions[0].id,
            enrolment_id=enrolled.id,
            mark="sleepy",
            actor=ACTOR,
        )
    cancel_session(memory_store, sessions[0].id, actor=ACTOR, reason="snow")
    with pytest.raises(ConflictError):
        record_attendance(
            memory_store,
            session_id=sessions[0].id,
            enrolment_id=enrolled.id,
            mark="present",
            actor=ACTOR,
        )
    # This offering includes no clay.
    with pytest.raises(ConflictError):
        issue_clay(memory_store, enrolment_id=enrolled.id, grams=100, actor=ACTOR)
    with pytest.raises(ValidationError):
        issue_clay(memory_store, enrolment_id=enrolled.id, grams=0, actor=ACTOR)


def test_makeup_and_move_refusals(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    sessions = list_sessions(memory_store, oid)
    with pytest.raises(ValidationError):
        add_makeup_session(
            memory_store, oid, windows()[0], actor=ACTOR, now=NOW + timedelta(days=365)
        )
    with pytest.raises(ValidationError):
        add_makeup_session(
            memory_store,
            oid,
            Window(windows()[0].start, windows()[0].start + timedelta(hours=1)),
            actor=ACTOR,
            now=NOW,
        )
    with pytest.raises(ConflictError):
        move_session(
            memory_store, sessions[0].id, windows()[1], actor=ACTOR, now=windows()[0].start
        )
    cancel_session(memory_store, sessions[1].id, actor=ACTOR, reason="snow")
    with pytest.raises(StateTransitionError):
        move_session(memory_store, sessions[1].id, windows()[0], actor=ACTOR, now=NOW)


def test_partial_instructor_pay_needs_reference_and_shows_unpaid(
    memory_store: Store,
) -> None:
    oid = offering_id(memory_store)
    sessions = list_sessions(memory_store, oid)
    complete_session(memory_store, sessions[0].id, actor=ACTOR, now=windows()[0].end)
    with pytest.raises(ValidationError):
        pay_instructor(memory_store, session_id=sessions[0].id, actor=ACTOR, amount_cents=100)
    pay_instructor(
        memory_store,
        session_id=sessions[0].id,
        actor=ACTOR,
        amount_cents=100,
        reference="advance part payment",
    )
    statement = instructor_statement(memory_store, get_offering(memory_store, oid).instructor_id)
    assert statement["paid_cents"] == 100
    assert statement["unpaid_cents"] == 8900


def test_all_cancelled_offering_stays_open_for_makeup(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    for session in list_sessions(memory_store, oid):
        cancel_session(memory_store, session.id, actor=ACTOR, reason="snow")
    assert get_offering(memory_store, oid).status != "completed"
    assert get_enrolment(memory_store, enrolled.id).status == "enrolled"
    makeup_window = Window(
        windows()[1].start + timedelta(days=2), windows()[1].end + timedelta(days=2)
    )
    makeup = add_makeup_session(memory_store, oid, makeup_window, actor=ACTOR, now=NOW)
    assert makeup.is_makeup


def test_enrol_after_cancelled_session_charges_remaining_share(
    memory_store: Store,
) -> None:
    oid = offering_id(memory_store)
    sessions = list_sessions(memory_store, oid)
    cancel_session(memory_store, sessions[0].id, actor=ACTOR, reason="snow", refund=True)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    assert enrolled.fee_charged_cents == 6000
    assert member_balance_cents(memory_store, ada) == 6000


def test_attendance_before_session_refused(memory_store: Store) -> None:
    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    session = list_sessions(memory_store, oid)[0]
    with pytest.raises(ConflictError, match="before the session"):
        record_attendance(
            memory_store,
            session_id=session.id,
            enrolment_id=enrolled.id,
            mark="present",
            actor=ACTOR,
            now=NOW,
        )
