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


def test_withdraw_pre_start_voids_and_promotes_fifo(memory_store: Store) -> None:
    from kilnkeeper.enrolments import get_enrolment, withdraw

    oid = offering_id(memory_store)
    ada, bob, cid, dee = (member(memory_store, name) for name in ("Ada", "Bob", "Cid", "Dee"))
    first = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    enrol(memory_store, offering_id=oid, member_id=bob, actor=ACTOR, now=NOW)
    waiting1 = enrol(
        memory_store, offering_id=oid, member_id=cid, actor=ACTOR, waitlist=True, now=NOW
    )
    waiting2 = enrol(
        memory_store, offering_id=oid, member_id=dee, actor=ACTOR, waitlist=True, now=NOW
    )
    withdrawn = withdraw(memory_store, first.id, actor=ACTOR, now=NOW)
    assert withdrawn.status == "withdrawn"
    assert member_balance_cents(memory_store, ada) == 0
    promoted = get_enrolment(memory_store, waiting1.id)
    assert promoted.status == "enrolled"
    assert promoted.fee_charged_cents == 12000
    assert member_balance_cents(memory_store, cid) == 12000
    assert get_enrolment(memory_store, waiting2.id).status == "waitlisted"
    with pytest.raises(ConflictError):
        withdraw(memory_store, first.id, actor=ACTOR, now=NOW)
    # Re-enrolling after withdrawal is a fresh row with a fresh charge.
    again = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, waitlist=True, now=NOW)
    assert again.id != first.id
    assert again.status == "waitlisted"


def test_withdraw_mid_course_prorated_refund(memory_store: Store) -> None:
    from kilnkeeper.enrolments import withdraw

    oid = offering_id(memory_store, fee_cents=10001)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    after_first = windows()[0].end + timedelta(hours=1)
    withdrawn = withdraw(memory_store, enrolled.id, actor=ACTOR, now=after_first)
    # Two sessions, one started: split 10001 as [5001, 5000], refund 5000.
    assert withdrawn.refund_cents == 5000
    assert member_balance_cents(memory_store, ada) == 5001


def test_refund_cap_and_session_idempotency(memory_store: Store) -> None:
    from kilnkeeper.enrolments import record_refund
    from kilnkeeper.offerings import list_sessions

    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    session_id = list_sessions(memory_store, oid)[0].id
    first = record_refund(
        memory_store,
        enrolled.id,
        amount_cents=6000,
        reason="session cancelled",
        actor=ACTOR,
        session_id=session_id,
    )
    again = record_refund(
        memory_store,
        enrolled.id,
        amount_cents=6000,
        reason="session cancelled",
        actor=ACTOR,
        session_id=session_id,
    )
    assert again == first
    assert member_balance_cents(memory_store, ada) == 6000
    with pytest.raises(ConflictError):
        record_refund(memory_store, enrolled.id, amount_cents=6001, reason="too much", actor=ACTOR)


def test_withdraw_after_session_cancel_refund_never_double_refunds(
    memory_store: Store,
) -> None:
    from kilnkeeper.class_sessions import cancel_session
    from kilnkeeper.enrolments import withdraw
    from kilnkeeper.offerings import list_sessions

    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    first_session = list_sessions(memory_store, oid)[0]
    cancel_session(memory_store, first_session.id, actor=ACTOR, reason="kiln down", refund=True)
    assert member_balance_cents(memory_store, ada) == 6000
    # Withdraw before any session was held: only the unrefunded half
    # comes back, the balance lands on zero, never negative.
    withdrawn = withdraw(memory_store, enrolled.id, actor=ACTOR, now=NOW)
    assert withdrawn.refund_cents == 12000
    assert member_balance_cents(memory_store, ada) == 0


def test_withdraw_after_cancelled_session_date_refunds_rest(memory_store: Store) -> None:
    from kilnkeeper.class_sessions import cancel_session
    from kilnkeeper.enrolments import withdraw
    from kilnkeeper.offerings import list_sessions

    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    first_session = list_sessions(memory_store, oid)[0]
    cancel_session(memory_store, first_session.id, actor=ACTOR, reason="kiln down", refund=True)
    after_first = windows()[0].end + timedelta(hours=1)
    withdrawn = withdraw(memory_store, enrolled.id, actor=ACTOR, now=after_first)
    # No session was ever held, so nothing is kept.
    assert withdrawn.refund_cents == 12000
    assert member_balance_cents(memory_store, ada) == 0


def test_withdraw_skips_clashing_waitlist_head(memory_store: Store) -> None:
    from kilnkeeper.enrolments import get_enrolment, withdraw

    oid = offering_id(memory_store, capacity=1)
    ada, bob, cid = (member(memory_store, name) for name in ("Ada", "Bob", "Cid"))
    first = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    head = enrol(memory_store, offering_id=oid, member_id=bob, actor=ACTOR, waitlist=True, now=NOW)
    second = enrol(
        memory_store, offering_id=oid, member_id=cid, actor=ACTOR, waitlist=True, now=NOW
    )
    # Bob books a wheel over the first session while only waitlisted.
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 9", actor=ACTOR)
    create_booking(
        memory_store,
        member_id=bob,
        resource_id=wheel.id,
        window=windows()[0],
        actor=ACTOR,
        now=NOW,
    )
    withdrawn = withdraw(memory_store, first.id, actor=ACTOR, now=NOW)
    assert withdrawn.status == "withdrawn"
    assert member_balance_cents(memory_store, ada) == 0
    # Bob keeps his queue place; Cid takes the seat.
    assert get_enrolment(memory_store, head.id).status == "waitlisted"
    assert get_enrolment(memory_store, second.id).status == "enrolled"
    assert member_balance_cents(memory_store, cid) == 12000


def test_session_refund_retry_at_cap_is_idempotent(memory_store: Store) -> None:
    from kilnkeeper.enrolments import record_refund
    from kilnkeeper.offerings import list_sessions

    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    enrolled = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    session_id = list_sessions(memory_store, oid)[0].id
    first = record_refund(
        memory_store,
        enrolled.id,
        amount_cents=12000,
        reason="all cancelled",
        actor=ACTOR,
        session_id=session_id,
    )
    again = record_refund(
        memory_store,
        enrolled.id,
        amount_cents=12000,
        reason="all cancelled",
        actor=ACTOR,
        session_id=session_id,
    )
    assert again == first
    assert member_balance_cents(memory_store, ada) == 0
    with pytest.raises(ConflictError):
        record_refund(
            memory_store,
            enrolled.id,
            amount_cents=6000,
            reason="different",
            actor=ACTOR,
            session_id=session_id,
        )


def test_enrol_refused_when_all_sessions_cancelled(memory_store: Store) -> None:
    from kilnkeeper.class_sessions import cancel_session
    from kilnkeeper.offerings import list_sessions

    oid = offering_id(memory_store)
    for session in list_sessions(memory_store, oid):
        cancel_session(memory_store, session.id, actor=ACTOR, reason="kiln down")
    ada = member(memory_store, "Ada")
    with pytest.raises(ConflictError, match="no scheduled sessions remain"):
        enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    assert member_balance_cents(memory_store, ada) == 0


def test_enrol_gift_card_tender_pays_fee(memory_store: Store) -> None:
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card

    oid = offering_id(memory_store)
    ada = member(memory_store, "Ada")
    issued = issue_gift_card(memory_store, amount_cents=20000, actor=ACTOR, now=NOW)
    assert issued.code is not None
    enrolled = enrol(
        memory_store,
        offering_id=oid,
        member_id=ada,
        actor=ACTOR,
        now=NOW,
        gift_card=issued.code,
    )
    assert enrolled.fee_charged_cents == 12000
    assert member_balance_cents(memory_store, ada) == 0
    assert card_balance(memory_store, issued.card.id) == 8000


def test_enrol_gift_card_refusals_roll_back(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card

    issued = issue_gift_card(memory_store, amount_cents=20000, actor=ACTOR, now=NOW)
    assert issued.code is not None
    free = offering_id(memory_store, fee_cents=0)
    ada = member(memory_store, "Ada")
    with pytest.raises(ValidationError, match="free enrolment"):
        enrol(
            memory_store,
            offering_id=free,
            member_id=ada,
            actor=ACTOR,
            now=NOW,
            gift_card=issued.code,
        )
    assert list_enrolments(memory_store, offering_id=free) == []
    assert card_balance(memory_store, issued.card.id) == 20000


def test_enrol_waitlist_gift_card_refused(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card

    issued = issue_gift_card(memory_store, amount_cents=20000, actor=ACTOR, now=NOW)
    assert issued.code is not None
    paid = offering_id(memory_store, capacity=1)
    bob, cid = member(memory_store, "Bob"), member(memory_store, "Cid")
    enrol(memory_store, offering_id=paid, member_id=bob, actor=ACTOR, now=NOW)
    with pytest.raises(ValidationError, match="seat is confirmed"):
        enrol(
            memory_store,
            offering_id=paid,
            member_id=cid,
            actor=ACTOR,
            now=NOW,
            waitlist=True,
            gift_card=issued.code,
        )
    assert [e.member_id for e in list_enrolments(memory_store, offering_id=paid)] == [bob]
    assert card_balance(memory_store, issued.card.id) == 20000


def test_withdraw_free_course_promotes_without_charges(memory_store: Store) -> None:
    from kilnkeeper.enrolments import withdraw

    oid = offering_id(memory_store, capacity=1, fee_cents=0)
    ada, bob = member(memory_store, "Ada"), member(memory_store, "Bob")
    first = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    waiting = enrol(
        memory_store,
        offering_id=oid,
        member_id=bob,
        actor=ACTOR,
        now=NOW,
        waitlist=True,
    )
    assert waiting.status == "waitlisted"
    withdraw(memory_store, first.id, actor=ACTOR, now=NOW)
    entries = {e.member_id: e for e in list_enrolments(memory_store, offering_id=oid)}
    assert entries[bob].status == "enrolled"
    assert entries[bob].fee_charged_cents == 0
    assert member_balance_cents(memory_store, ada) == 0
    assert member_balance_cents(memory_store, bob) == 0


def test_enrol_class_vs_class_clash(memory_store: Store) -> None:
    from kilnkeeper.instructors import create_instructor
    from kilnkeeper.offerings import schedule_offering
    from kilnkeeper.resources import create_resource
    from test_offerings import windows

    first = offering_id(memory_store)
    from kilnkeeper.offerings import get_offering

    course_id = get_offering(memory_store, first).course_id
    ada = member(memory_store, "Ada")
    enrol(memory_store, offering_id=first, member_id=ada, actor=ACTOR, now=NOW)
    instructor = create_instructor(
        memory_store,
        name="Grace",
        email="grace@example.org",
        actor=ACTOR,
        hourly_pay_cents=4500,
    )
    room = create_resource(memory_store, kind="room", name="Annex", actor=ACTOR, capacity=1)
    second = schedule_offering(
        memory_store,
        course_id=course_id,
        instructor_id=instructor.id,
        room_resource_id=room.id,
        windows=windows(),
        actor=ACTOR,
        wheel_count=0,
        now=NOW,
    )
    with pytest.raises(ConflictError, match="overlapping"):
        enrol(memory_store, offering_id=second.id, member_id=ada, actor=ACTOR, now=NOW)
    assert list_enrolments(memory_store, offering_id=second.id) == []
    assert member_balance_cents(memory_store, ada) == 12000


def test_withdraw_waitlisted_keeps_queue(memory_store: Store) -> None:
    from kilnkeeper.enrolments import withdraw

    oid = offering_id(memory_store, capacity=1)
    ada, bob, cid = (member(memory_store, name) for name in ("Ada", "Bob", "Cid"))
    enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    waiting_bob = enrol(
        memory_store,
        offering_id=oid,
        member_id=bob,
        actor=ACTOR,
        now=NOW,
        waitlist=True,
    )
    enrol(
        memory_store,
        offering_id=oid,
        member_id=cid,
        actor=ACTOR,
        now=NOW,
        waitlist=True,
    )
    withdraw(memory_store, waiting_bob.id, actor=ACTOR, now=NOW)
    entries = {e.member_id: e.status for e in list_enrolments(memory_store, offering_id=oid)}
    assert entries == {ada: "enrolled", bob: "withdrawn", cid: "waitlisted"}
    assert member_balance_cents(memory_store, bob) == 0


def test_promotion_skips_left_member(memory_store: Store) -> None:
    from kilnkeeper.enrolments import get_enrolment, withdraw

    oid = offering_id(memory_store, capacity=1)
    ada, bob, cid = (member(memory_store, name) for name in ("Ada", "Bob", "Cid"))
    first = enrol(memory_store, offering_id=oid, member_id=ada, actor=ACTOR, now=NOW)
    waiting_bob = enrol(
        memory_store, offering_id=oid, member_id=bob, actor=ACTOR, waitlist=True, now=NOW
    )
    waiting_cid = enrol(
        memory_store, offering_id=oid, member_id=cid, actor=ACTOR, waitlist=True, now=NOW
    )
    set_member_status(memory_store, bob, "left", actor=ACTOR)
    withdraw(memory_store, first.id, actor=ACTOR, now=NOW)
    assert get_enrolment(memory_store, waiting_bob.id).status == "waitlisted"
    assert member_balance_cents(memory_store, bob) == 0
    assert get_enrolment(memory_store, waiting_cid.id).status == "enrolled"
