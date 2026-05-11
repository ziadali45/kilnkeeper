from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.firing_queue import (
    cancel_entry,
    enqueue_piece,
    expire_entries,
    list_entries,
    queue_position,
)
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.pieces import create_piece, get_piece, transition_piece
from kilnkeeper.programs import create_program
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store

ACTOR = "desk"
NOW = datetime(2027, 5, 1, 9, tzinfo=UTC)


def _member(store: Store, email: str = "ada@example.org") -> int:
    return create_member(store, name="Ada", email=email, actor=ACTOR).id


def _piece(store: Store, member_id: int, *, units: int = 1, state: str = "trimmed") -> int:
    piece = create_piece(
        store,
        member_id=member_id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=300,
        shelf_units=units,
        actor=ACTOR,
    )
    if state != "thrown":
        transition_piece(store, piece.id, "drying", actor=ACTOR)
        transition_piece(store, piece.id, "trimmed", actor=ACTOR)
    if state == "glazing":
        transition_piece(store, piece.id, "bisque_queued", actor=ACTOR)
        transition_piece(store, piece.id, "bisque_fired", actor=ACTOR)
        transition_piece(store, piece.id, "glazing", actor=ACTOR)
    return piece.id


def test_enqueue_keeps_piece_state_and_refuses_duplicates(memory_store: Store) -> None:
    member_id = _member(memory_store)
    piece_id = _piece(memory_store, member_id)
    entry = enqueue_piece(memory_store, piece_id, kind="bisque", actor=ACTOR, now=NOW)
    assert entry.status == "waiting"
    assert entry.priority_name == "normal"
    # The queue row waits; the piece itself does not move.
    assert get_piece(memory_store, piece_id).state == "trimmed"
    with pytest.raises(ConflictError, match="already has live"):
        enqueue_piece(memory_store, piece_id, kind="bisque", actor=ACTOR, now=NOW)
    assert [item.id for item in list_entries(memory_store, status="waiting")] == [entry.id]
    assert queue_position(memory_store, entry.id) == 1


def test_enqueue_validation(memory_store: Store) -> None:
    member_id = _member(memory_store)
    thrown = _piece(memory_store, member_id, state="thrown")
    with pytest.raises(StateTransitionError, match="cannot queue"):
        enqueue_piece(memory_store, thrown, kind="bisque", actor=ACTOR, now=NOW)
    piece_id = _piece(memory_store, member_id)
    with pytest.raises(ValidationError, match="rush fee needs rush"):
        enqueue_piece(
            memory_store, piece_id, kind="bisque", actor=ACTOR, rush_fee_cents=500, now=NOW
        )
    with pytest.raises(ValidationError, match="expiry must be in the future"):
        enqueue_piece(
            memory_store,
            piece_id,
            kind="bisque",
            actor=ACTOR,
            expires_at=NOW - timedelta(days=1),
            now=NOW,
        )
    glaze = create_program(
        memory_store,
        name="Cone 6",
        kind="glaze",
        target_temp_c=1222,
        ramp_c_per_hour=200,
        actor=ACTOR,
    )
    with pytest.raises(ValidationError, match="not bisque"):
        enqueue_piece(
            memory_store,
            piece_id,
            kind="bisque",
            actor=ACTOR,
            preferred_program_id=glaze.id,
            now=NOW,
        )
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    with pytest.raises(ValidationError, match="not a kiln"):
        enqueue_piece(
            memory_store,
            piece_id,
            kind="bisque",
            actor=ACTOR,
            preferred_kiln_resource_id=wheel.id,
            now=NOW,
        )
    set_member_status(memory_store, member_id, "left", actor=ACTOR)
    with pytest.raises(ConflictError, match="has left"):
        enqueue_piece(memory_store, piece_id, kind="bisque", actor=ACTOR, now=NOW)


def test_cancel_expire_and_aging_order(memory_store: Store) -> None:
    member_id = _member(memory_store)
    old = enqueue_piece(
        memory_store,
        _piece(memory_store, member_id),
        kind="bisque",
        actor=ACTOR,
        priority="low",
        now=NOW - timedelta(days=20),
    )
    rush = enqueue_piece(
        memory_store,
        _piece(memory_store, member_id),
        kind="bisque",
        actor=ACTOR,
        priority="rush",
        rush_fee_cents=500,
        now=NOW,
    )
    normal = enqueue_piece(
        memory_store,
        _piece(memory_store, member_id),
        kind="bisque",
        actor=ACTOR,
        expires_at=NOW + timedelta(days=1),
        now=NOW,
    )
    # Aged low (20 days) ties normal and wins on enqueue time;
    # rush still heads the queue.
    assert queue_position(memory_store, rush.id, now=NOW) == 1
    assert queue_position(memory_store, old.id, now=NOW) == 2
    assert queue_position(memory_store, normal.id, now=NOW) == 3
    cancelled = cancel_entry(memory_store, rush.id, actor=ACTOR, reason="changed mind")
    assert cancelled.status == "cancelled"
    with pytest.raises(StateTransitionError, match="cannot be cancelled"):
        cancel_entry(memory_store, rush.id, actor=ACTOR)
    expired = expire_entries(memory_store, actor=ACTOR, now=NOW + timedelta(days=2))
    assert [entry.id for entry in expired] == [normal.id]
    assert expire_entries(memory_store, actor=ACTOR, now=NOW + timedelta(days=3)) == []
    assert queue_position(memory_store, old.id, now=NOW) == 1


def test_queue_hooks_assign_requeue_fulfil_and_rush_money(memory_store: Store) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.firing_queue import get_entry
    from kilnkeeper.load_items import add_piece_to_load, remove_piece_from_load
    from kilnkeeper.loads import cancel_load, cool_load, plan_load, start_load, unload_load
    from kilnkeeper.programs import create_program
    from kilnkeeper.resources import create_resource
    from kilnkeeper.timewin import Window

    member_id = _member(memory_store)
    kiln = create_resource(
        memory_store,
        kind="kiln",
        name="Kiln 1",
        actor=ACTOR,
        capacity=10,
        max_temp_c=1300,
    )
    program = create_program(
        memory_store,
        name="Bisque",
        kind="bisque",
        target_temp_c=1000,
        ramp_c_per_hour=200,
        hold_minutes=10,
        cool_minutes=60,
        fee_per_unit_cents=250,
        actor=ACTOR,
    )
    piece_id = _piece(memory_store, member_id, units=2)
    entry = enqueue_piece(
        memory_store,
        piece_id,
        kind="bisque",
        actor=ACTOR,
        priority="rush",
        rush_fee_cents=500,
        now=NOW,
    )
    window = Window(NOW + timedelta(days=1), NOW + timedelta(days=1, hours=12))
    load = plan_load(
        memory_store, kiln_resource_id=kiln.id, program_id=program.id, window=window, actor=ACTOR
    )
    item = add_piece_to_load(memory_store, load.id, piece_id, actor=ACTOR)
    assert get_entry(memory_store, entry.id).status == "assigned"
    assert item.rush_fee_cents == 500
    assert item.fee_cents == 2 * 250 + 500
    assert item.gross_fee_cents == item.fee_cents
    remove_piece_from_load(memory_store, load.id, piece_id, actor=ACTOR)
    assert get_entry(memory_store, entry.id).status == "waiting"
    assert member_balance_cents(memory_store, member_id) == 0
    add_piece_to_load(memory_store, load.id, piece_id, actor=ACTOR)
    cancel_load(memory_store, load.id, actor=ACTOR)
    assert get_entry(memory_store, entry.id).status == "waiting"
    load2 = plan_load(
        memory_store,
        kiln_resource_id=kiln.id,
        program_id=program.id,
        window=Window(NOW + timedelta(days=2), NOW + timedelta(days=2, hours=12)),
        actor=ACTOR,
    )
    add_piece_to_load(memory_store, load2.id, piece_id, actor=ACTOR)
    start_load(memory_store, load2.id, actor=ACTOR)
    cool_load(memory_store, load2.id, actor=ACTOR)
    unload_load(memory_store, load2.id, actor=ACTOR, outcomes={piece_id: "cracked"})
    assert get_entry(memory_store, entry.id).status == "fulfilled"
    assert member_balance_cents(memory_store, member_id) == 1000


def test_doctor_warns_on_stale_queue_entry(memory_store: Store) -> None:
    from kilnkeeper.doctor import run_doctor

    member_id = _member(memory_store)
    piece_id = _piece(memory_store, member_id)
    enqueue_piece(
        memory_store,
        piece_id,
        kind="bisque",
        actor=ACTOR,
        now=NOW - timedelta(days=40),
    )
    checks = {
        check["name"]: check
        for check in run_doctor(memory_store, now=NOW)["checks"]  # type: ignore[union-attr]
    }
    assert checks["firing_queue_integrity"]["status"] == "ok"
    assert checks["firing_queue_stale"]["status"] == "warn"
    assert checks["notifications_stale"]["status"] == "ok"


def test_firing_queue_report(memory_store: Store) -> None:
    from kilnkeeper.reports.firing_queue import firing_queue_report

    member_id = _member(memory_store)
    create_resource(
        memory_store, kind="kiln", name="Kiln 1", actor=ACTOR, capacity=10, max_temp_c=1300
    )
    old = _piece(memory_store, member_id, units=3)
    enqueue_piece(
        memory_store,
        old,
        kind="bisque",
        actor=ACTOR,
        priority="rush",
        rush_fee_cents=500,
        now=NOW - timedelta(days=20),
    )
    fresh = _piece(memory_store, member_id, units=2)
    enqueue_piece(memory_store, fresh, kind="bisque", actor=ACTOR, now=NOW)
    report = firing_queue_report(memory_store, now=NOW)
    assert report["waiting_entries"] == 2
    assert report["waiting_units"] == 5
    assert report["rush_entries"] == 1
    assert report["pending_rush_fee_cents"] == 500
    assert report["in_service_kiln_capacity"] == 10
    oldest = report["oldest_waiting"]  # type: ignore[assignment]
    assert oldest[0]["wait_days"] == 20 and oldest[0]["stale"] is True
    assert oldest[1]["stale"] is False
    with pytest.raises(ValidationError):
        firing_queue_report(memory_store, stale_days=-1)
    with pytest.raises(ValidationError):
        firing_queue_report(memory_store, limit=0)


def test_cracking_queued_piece_cancels_entry(memory_store: Store) -> None:
    member_id = _member(memory_store)
    piece_id = _piece(memory_store, member_id)
    entry = enqueue_piece(memory_store, piece_id, kind="bisque", actor=ACTOR, now=NOW)
    transition_piece(memory_store, piece_id, "cracked", actor=ACTOR)
    assert list_entries(memory_store, status="waiting") == []
    cancelled = list_entries(memory_store, status="cancelled")
    assert [item.id for item in cancelled] == [entry.id]


def test_assign_entry_kind_mismatch_refused(memory_store: Store) -> None:
    from kilnkeeper.firing_queue import assign_entry
    from kilnkeeper.loads import plan_load
    from kilnkeeper.timewin import Window

    member_id = _member(memory_store)
    kiln = create_resource(
        memory_store,
        kind="kiln",
        name="Kiln 1",
        actor=ACTOR,
        capacity=10,
        max_temp_c=1300,
    )
    glaze = create_program(
        memory_store,
        name="Glaze",
        kind="glaze",
        target_temp_c=1200,
        ramp_c_per_hour=200,
        actor=ACTOR,
    )
    piece_id = _piece(memory_store, member_id)
    entry = enqueue_piece(memory_store, piece_id, kind="bisque", actor=ACTOR, now=NOW)
    load = plan_load(
        memory_store,
        kiln_resource_id=kiln.id,
        program_id=glaze.id,
        window=Window(NOW + timedelta(days=1), NOW + timedelta(days=1, hours=12)),
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="cannot join"):
        assign_entry(memory_store, entry.id, load_id=load.id, actor=ACTOR)


def test_rush_priority_needs_fee(memory_store: Store) -> None:
    member_id = _member(memory_store)
    piece_id = _piece(memory_store, member_id)
    with pytest.raises(ValidationError, match="rush fee"):
        enqueue_piece(
            memory_store,
            piece_id,
            kind="bisque",
            actor=ACTOR,
            priority="rush",
            now=NOW,
        )
