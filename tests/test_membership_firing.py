"""Membership firing-unit coverage across the kiln load lifecycle."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kilnkeeper.allowance import allowance_balance
from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.load_items import add_piece_to_load, remove_piece_from_load
from kilnkeeper.loads import (
    cancel_load,
    cool_load,
    plan_load,
    start_load,
    unload_load,
)
from kilnkeeper.members import create_member
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import sell_period
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.programs import create_program
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "kiln-tech"
UTC = timezone.utc
START = datetime(2027, 3, 1, 9, tzinfo=UTC)


def at(day: int, hour: int) -> datetime:
    return datetime(2027, 3, day, hour, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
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
    plan = create_plan(
        memory_store,
        name="Monthly Maker",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=90,
        included_firing_units=3,
        max_freeze_days=14,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=member.id, plan_id=plan.id, actor=ACTOR, starts_at=START
    )
    return {
        "member": member.id,
        "kiln": kiln.id,
        "program": program.id,
        "period": period.id,
    }


def trimmed_piece(store: Store, member_id: int, units: int) -> int:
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


def plan(store: Store, ids: dict[str, int], day: int = 2) -> int:
    load = plan_load(
        store,
        kiln_resource_id=ids["kiln"],
        program_id=ids["program"],
        window=Window(at(day, 8), at(day + 1, 8)),
        actor=ACTOR,
    )
    return load.id


def test_partial_firing_coverage_settles_at_unload(
    memory_store: Store, studio: dict[str, int]
) -> None:
    load_id = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"], units=5)
    item = add_piece_to_load(memory_store, load_id, piece_id, actor=ACTOR)
    assert item.gross_fee_cents == 1250
    assert item.covered_units == 3
    assert item.fee_cents == 500
    assert item.membership_period_id == studio["period"]
    assert allowance_balance(memory_store, studio["period"], "firing_units") == 0
    start_load(memory_store, load_id, actor=ACTOR)
    cool_load(memory_store, load_id, actor=ACTOR)
    unload_load(memory_store, load_id, actor=ACTOR)
    charges = list_charges(memory_store, member_id=studio["member"])
    assert [(c.kind, c.amount_cents) for c in charges] == [
        ("membership", 9000),
        ("firing", 500),
    ]
    assert allowance_balance(memory_store, studio["period"], "firing_units") == 0


def test_two_pieces_compete_for_last_units(memory_store: Store, studio: dict[str, int]) -> None:
    load_id = plan(memory_store, studio)
    first = trimmed_piece(memory_store, studio["member"], units=2)
    second = trimmed_piece(memory_store, studio["member"], units=2)
    item_first = add_piece_to_load(memory_store, load_id, first, actor=ACTOR)
    item_second = add_piece_to_load(memory_store, load_id, second, actor=ACTOR)
    assert item_first.covered_units == 2
    assert item_second.covered_units == 1
    assert item_second.fee_cents == 250


def test_remove_piece_releases_units(memory_store: Store, studio: dict[str, int]) -> None:
    load_id = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"], units=3)
    add_piece_to_load(memory_store, load_id, piece_id, actor=ACTOR)
    assert allowance_balance(memory_store, studio["period"], "firing_units") == 0
    remove_piece_from_load(memory_store, load_id, piece_id, actor=ACTOR)
    assert allowance_balance(memory_store, studio["period"], "firing_units") == 3
    # Re-adding reserves again under the new item id.
    item = add_piece_to_load(memory_store, load_id, piece_id, actor=ACTOR)
    assert item.covered_units == 3
    assert item.fee_cents == 0


def test_cancel_load_releases_units(memory_store: Store, studio: dict[str, int]) -> None:
    load_id = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"], units=2)
    add_piece_to_load(memory_store, load_id, piece_id, actor=ACTOR)
    cancel_load(memory_store, load_id, actor=ACTOR)
    assert allowance_balance(memory_store, studio["period"], "firing_units") == 3
    assert member_balance_cents(memory_store, studio["member"]) == 9000


def test_cracked_outcome_still_consumes_units(memory_store: Store, studio: dict[str, int]) -> None:
    load_id = plan(memory_store, studio)
    piece_id = trimmed_piece(memory_store, studio["member"], units=2)
    add_piece_to_load(memory_store, load_id, piece_id, actor=ACTOR)
    start_load(memory_store, load_id, actor=ACTOR)
    cool_load(memory_store, load_id, actor=ACTOR)
    unload_load(memory_store, load_id, actor=ACTOR, outcomes={piece_id: "cracked"})
    assert allowance_balance(memory_store, studio["period"], "firing_units") == 1
    # Fully covered, so no firing charge despite the outcome.
    assert member_balance_cents(memory_store, studio["member"]) == 9000
