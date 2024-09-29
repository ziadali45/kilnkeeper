from datetime import datetime, timezone

import pytest

from kilnkeeper.bookings import create_booking
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.load_items import add_piece_to_load, remove_piece_from_load
from kilnkeeper.loads import (
    cancel_load,
    cool_load,
    list_loads,
    load_items,
    plan_load,
    start_load,
    unload_load,
)
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, get_piece, transition_piece
from kilnkeeper.programs import create_program
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "kiln-tech"
UTC = timezone.utc


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 3, day, hour, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    kiln = create_resource(
        memory_store, kind="kiln", name="Big Kiln", actor=ACTOR, capacity=4, max_temp_c=1300
    )
    small = create_resource(
        memory_store, kind="kiln", name="Small Kiln", actor=ACTOR, capacity=2, max_temp_c=1100
    )
    bisque = create_program(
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
    glaze = create_program(
        memory_store,
        name="Cone 6",
        kind="glaze",
        target_temp_c=1222,
        ramp_c_per_hour=200,
        actor=ACTOR,
    )
    return {
        "member": member.id,
        "kiln": kiln.id,
        "small": small.id,
        "bisque": bisque.id,
        "glaze": glaze.id,
    }


def trimmed_piece(store: Store, member_id: int, units: int = 1) -> int:
    piece = create_piece(
        store,
        member_id=member_id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=400,
        shelf_units=units,
        actor=ACTOR,
    )
    transition_piece(store, piece.id, "drying", actor=ACTOR)
    transition_piece(store, piece.id, "trimmed", actor=ACTOR)
    return piece.id


def plan(store: Store, ids: dict[str, int], **overrides: object) -> object:
    kwargs: dict[str, object] = {
        "kiln_resource_id": ids["kiln"],
        "program_id": ids["bisque"],
        "window": Window(at(2, 8), at(3, 8)),
        "actor": ACTOR,
    }
    kwargs.update(overrides)
    return plan_load(store, **kwargs)  # type: ignore[arg-type]


def test_plan_rejects_over_temperature_and_short_window(
    memory_store: Store, studio: dict[str, int]
) -> None:
    with pytest.raises(ConflictError):
        plan(memory_store, studio, kiln_resource_id=studio["small"], program_id=studio["glaze"])
    with pytest.raises(ValidationError):
        plan(memory_store, studio, window=Window(at(2, 8), at(2, 10)))


def test_plan_rejects_overlapping_load(memory_store: Store, studio: dict[str, int]) -> None:
    plan(memory_store, studio)
    with pytest.raises(ConflictError):
        plan(memory_store, studio, window=Window(at(2, 20), at(3, 20)))


def test_full_firing_cycle_moves_pieces(memory_store: Store, studio: dict[str, int]) -> None:
    load = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"], units=2)
    item = add_piece_to_load(memory_store, load.id, piece_id, actor=ACTOR)  # type: ignore[attr-defined]
    assert item.fee_cents == 500
    assert get_piece(memory_store, piece_id).state == "bisque_queued"
    start_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    cool_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    unload_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    assert get_piece(memory_store, piece_id).state == "bisque_fired"
    assert load_items(memory_store, load.id)[0].outcome == "ok"  # type: ignore[attr-defined]


def test_capacity_and_state_rules(memory_store: Store, studio: dict[str, int]) -> None:
    load = plan(memory_store, studio)
    big = trimmed_piece(memory_store, studio["member"], units=3)
    add_piece_to_load(memory_store, load.id, big, actor=ACTOR)  # type: ignore[attr-defined]
    another = trimmed_piece(memory_store, studio["member"], units=2)
    with pytest.raises(ConflictError):
        add_piece_to_load(memory_store, load.id, another, actor=ACTOR)  # type: ignore[attr-defined]
    thrown = create_piece(
        memory_store,
        member_id=studio["member"],
        title="Bowl",
        clay_body="porcelain",
        weight_grams=300,
        actor=ACTOR,
    )
    with pytest.raises(StateTransitionError):
        add_piece_to_load(memory_store, load.id, thrown.id, actor=ACTOR)  # type: ignore[attr-defined]


def test_remove_and_cancel_hand_pieces_back(memory_store: Store, studio: dict[str, int]) -> None:
    load = plan(memory_store, studio)
    first = trimmed_piece(memory_store, studio["member"])
    second = trimmed_piece(memory_store, studio["member"])
    add_piece_to_load(memory_store, load.id, first, actor=ACTOR)  # type: ignore[attr-defined]
    add_piece_to_load(memory_store, load.id, second, actor=ACTOR)  # type: ignore[attr-defined]
    remove_piece_from_load(memory_store, load.id, first, actor=ACTOR)  # type: ignore[attr-defined]
    assert get_piece(memory_store, first).state == "trimmed"
    cancel_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    assert get_piece(memory_store, second).state == "trimmed"
    assert [load_.state for load_ in list_loads(memory_store)] == ["cancelled"]


def test_empty_load_cannot_fire_and_cracked_outcome(
    memory_store: Store, studio: dict[str, int]
) -> None:
    load = plan(memory_store, studio)
    with pytest.raises(ConflictError):
        start_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    piece_id = trimmed_piece(memory_store, studio["member"])
    add_piece_to_load(memory_store, load.id, piece_id, actor=ACTOR)  # type: ignore[attr-defined]
    start_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    with pytest.raises(StateTransitionError):
        unload_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    cool_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    unload_load(memory_store, load.id, actor=ACTOR, outcomes={piece_id: "cracked"})  # type: ignore[attr-defined]
    assert get_piece(memory_store, piece_id).state == "cracked"


def test_manual_transition_cannot_wedge_a_load(memory_store: Store, studio: dict[str, int]) -> None:
    load = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"])
    add_piece_to_load(memory_store, load.id, piece_id, actor=ACTOR)  # type: ignore[attr-defined]
    with pytest.raises(ConflictError) as caught:
        transition_piece(memory_store, piece_id, "cracked", actor=ACTOR)
    assert caught.value.details["load_id"] == load.id  # type: ignore[attr-defined]
    assert get_piece(memory_store, piece_id).state == "bisque_queued"
    start_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    cool_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    unload_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    assert get_piece(memory_store, piece_id).state == "bisque_fired"


def test_piece_cannot_join_two_active_loads(memory_store: Store, studio: dict[str, int]) -> None:
    first = plan(memory_store, studio)
    second = plan(memory_store, studio, window=Window(at(4, 8), at(5, 8)))
    piece_id = trimmed_piece(memory_store, studio["member"])
    add_piece_to_load(memory_store, first.id, piece_id, actor=ACTOR)  # type: ignore[attr-defined]
    with pytest.raises(ConflictError):
        add_piece_to_load(memory_store, second.id, piece_id, actor=ACTOR)  # type: ignore[attr-defined]


def test_unload_survives_legacy_hand_moved_piece(
    memory_store: Store, studio: dict[str, int]
) -> None:
    load = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"])
    add_piece_to_load(memory_store, load.id, piece_id, actor=ACTOR)  # type: ignore[attr-defined]
    # Simulate data written before the load-membership guard existed.
    with memory_store.transaction():
        memory_store.execute("UPDATE pieces SET state = 'cracked' WHERE id = ?", (piece_id,))
    start_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    cool_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    unload_load(memory_store, load.id, actor=ACTOR)  # type: ignore[attr-defined]
    assert get_piece(memory_store, piece_id).state == "cracked"
    assert load_items(memory_store, load.id)[0].outcome == "cracked"  # type: ignore[attr-defined]


def test_kiln_booking_and_load_cross_check(memory_store: Store, studio: dict[str, int]) -> None:
    load = plan(memory_store, studio)
    with pytest.raises(ConflictError) as caught:
        create_booking(
            memory_store,
            member_id=studio["member"],
            resource_id=studio["kiln"],
            window=Window(at(2, 10), at(2, 12)),
            actor=ACTOR,
            now=at(1, 9),
        )
    assert caught.value.details["load_id"] == load.id  # type: ignore[attr-defined]
    # A booking after the load window is fine.
    create_booking(
        memory_store,
        member_id=studio["member"],
        resource_id=studio["kiln"],
        window=Window(at(3, 8), at(3, 10)),
        actor=ACTOR,
        now=at(1, 9),
    )


def test_plan_load_refuses_over_member_kiln_booking(
    memory_store: Store, studio: dict[str, int]
) -> None:
    create_booking(
        memory_store,
        member_id=studio["member"],
        resource_id=studio["kiln"],
        window=Window(at(2, 10), at(2, 12)),
        actor=ACTOR,
        now=at(1, 9),
    )
    with pytest.raises(ConflictError) as caught:
        plan(memory_store, studio)
    assert "booking_id" in caught.value.details
