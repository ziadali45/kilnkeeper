from __future__ import annotations

from datetime import UTC, datetime, timedelta

from kilnkeeper.billing import create_charge
from kilnkeeper.bookings import create_booking
from kilnkeeper.members import create_member
from kilnkeeper.notifications import set_preference
from kilnkeeper.notify_generate import generate_notifications
from kilnkeeper.notify_outbox import list_messages
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "desk"
NOW = datetime(2027, 5, 1, 9, tzinfo=UTC)


def _member(store: Store, email: str = "ada@example.org") -> int:
    return create_member(store, name="Ada", email=email, actor=ACTOR).id


def test_booking_and_piece_generators_idempotent(memory_store: Store) -> None:
    member_id = _member(memory_store)
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    create_booking(
        memory_store,
        member_id=member_id,
        resource_id=wheel.id,
        window=Window(NOW + timedelta(hours=5), NOW + timedelta(hours=7)),
        actor=ACTOR,
    )
    create_booking(
        memory_store,
        member_id=member_id,
        resource_id=wheel.id,
        window=Window(NOW + timedelta(days=3), NOW + timedelta(days=3, hours=2)),
        actor=ACTOR,
    )
    piece = create_piece(
        memory_store,
        member_id=member_id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=300,
        actor=ACTOR,
        initial_state="ready",
    )
    assert piece.state == "ready"
    report = generate_notifications(memory_store, actor=ACTOR, now=NOW)
    assert report.created == 2
    assert report.by_kind == {"booking_reminder": 1, "piece_ready": 1}
    again = generate_notifications(memory_store, actor=ACTOR, now=NOW)
    assert again.created == 0 and again.existing == 2
    dry = generate_notifications(memory_store, dry_run=True, now=NOW)
    assert dry.created == 0 and dry.existing == 2
    assert len(list_messages(memory_store)) == 2


def test_opted_out_skipped_and_stale_cancelled(memory_store: Store) -> None:
    member_id = _member(memory_store)
    piece = create_piece(
        memory_store,
        member_id=member_id,
        title="Bowl",
        clay_body="stoneware",
        weight_grams=300,
        actor=ACTOR,
        initial_state="ready",
    )
    set_preference(memory_store, member_id, kind="piece_ready", opted_out=True, actor=ACTOR)
    report = generate_notifications(memory_store, actor=ACTOR, kind="piece_ready", now=NOW)
    assert report.created == 0 and report.skipped_opted_out == 1
    set_preference(memory_store, member_id, kind="piece_ready", opted_out=False, actor=ACTOR)
    assert (
        generate_notifications(memory_store, actor=ACTOR, kind="piece_ready", now=NOW).created == 1
    )
    transition_piece(memory_store, piece.id, "picked_up", actor=ACTOR)
    report = generate_notifications(memory_store, actor=ACTOR, kind="piece_ready", now=NOW)
    assert report.cancelled_stale == 1
    assert list_messages(memory_store)[0].status == "cancelled"


def test_aged_balance_generator(memory_store: Store) -> None:
    member_id = _member(memory_store)
    create_charge(
        memory_store,
        member_id=member_id,
        kind="manual",
        amount_cents=4200,
        description="old shelf fees",
        actor=ACTOR,
    )
    # Inside a long grace window, no reminder yet.
    report = generate_notifications(
        memory_store, actor=ACTOR, kind="overdue_balance", grace_days=3650, now=NOW
    )
    assert report.created == 0
    later = NOW + timedelta(days=30)
    report = generate_notifications(memory_store, actor=ACTOR, kind="overdue_balance", now=later)
    assert report.created == 1
    message = list_messages(memory_store, kind="overdue_balance")[0]
    assert "42.00" in message.body
    assert "past due" not in message.body
    again = generate_notifications(memory_store, actor=ACTOR, kind="overdue_balance", now=later)
    assert again.created == 0 and again.existing == 1


def test_membership_expiring_generator(memory_store: Store) -> None:
    from kilnkeeper.membership_plans import create_plan
    from kilnkeeper.memberships import sell_period

    member_id = _member(memory_store)
    plan = create_plan(
        memory_store,
        name="Monthly",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=600,
        included_firing_units=10,
        actor=ACTOR,
    )
    sell_period(
        memory_store,
        member_id=member_id,
        plan_id=plan.id,
        actor=ACTOR,
        starts_at=NOW - timedelta(days=25),
    )
    report = generate_notifications(memory_store, actor=ACTOR, kind="membership_expiring", now=NOW)
    assert report.created == 1
    again = generate_notifications(memory_store, actor=ACTOR, kind="membership_expiring", now=NOW)
    assert again.created == 0 and again.existing == 1
    message = list_messages(memory_store, kind="membership_expiring")[0]
    assert "Monthly" in message.body


def test_waitlist_offer_generator(memory_store: Store) -> None:
    from kilnkeeper.bookings import cancel_booking
    from kilnkeeper.waitlist import join_waitlist

    ada = _member(memory_store)
    grace = create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR).id
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    window = Window(NOW + timedelta(days=1), NOW + timedelta(days=1, hours=2))
    booking = create_booking(
        memory_store, member_id=ada, resource_id=wheel.id, window=window, actor=ACTOR
    )
    join_waitlist(
        memory_store,
        member_id=grace,
        resource_id=wheel.id,
        window=window,
        actor=ACTOR,
        now=NOW,
    )
    cancel_booking(memory_store, booking.id, actor=ACTOR, now=NOW)
    report = generate_notifications(memory_store, actor=ACTOR, kind="waitlist_offer", now=NOW)
    assert report.created == 1
    message = list_messages(memory_store, kind="waitlist_offer")[0]
    assert message.member_id == grace
    assert "Wheel 1" in message.body


def test_generate_dry_run_writes_nothing(memory_store: Store) -> None:
    member_id = _member(memory_store)
    create_piece(
        memory_store,
        member_id=member_id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=300,
        actor=ACTOR,
        initial_state="ready",
    )
    dry = generate_notifications(memory_store, dry_run=True, now=NOW)
    assert dry.created == 1
    assert dry.dry_run is True
    assert list_messages(memory_store) == []
    real = generate_notifications(memory_store, actor=ACTOR, now=NOW)
    assert real.created == 1
    assert len(list_messages(memory_store)) == 1


def test_left_member_skipped_by_generators(memory_store: Store) -> None:
    from kilnkeeper.members import set_member_status

    member_id = _member(memory_store)
    create_piece(
        memory_store,
        member_id=member_id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=300,
        actor=ACTOR,
        initial_state="ready",
    )
    set_member_status(memory_store, member_id, "left", actor=ACTOR)
    report = generate_notifications(memory_store, actor=ACTOR, now=NOW)
    assert report.created == 0
    assert list_messages(memory_store) == []


def test_generate_unknown_kind_refused(memory_store: Store) -> None:
    import pytest

    from kilnkeeper.errors import ValidationError

    with pytest.raises(ValidationError):
        generate_notifications(memory_store, actor=ACTOR, kind="manual", now=NOW)
    with pytest.raises(ValidationError):
        generate_notifications(memory_store, actor=ACTOR, kind="bogus", now=NOW)
