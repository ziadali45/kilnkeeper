from datetime import datetime, timezone

import pytest

from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.load_items import add_piece_to_load
from kilnkeeper.loads import cool_load, plan_load, start_load, unload_load
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.programs import create_program
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "kiln-tech"
UTC = timezone.utc


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    grace = create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    kiln = create_resource(
        memory_store, kind="kiln", name="Big Kiln", actor=ACTOR, capacity=10, max_temp_c=1300
    )
    program = create_program(
        memory_store,
        name="Bisque 04",
        kind="bisque",
        target_temp_c=1060,
        ramp_c_per_hour=200,
        fee_per_unit_cents=250,
        actor=ACTOR,
    )
    return {"ada": ada.id, "grace": grace.id, "kiln": kiln.id, "program": program.id}


def trimmed(store: Store, member_id: int, units: int) -> int:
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


def test_unload_charges_each_owner(memory_store: Store, studio: dict[str, int]) -> None:
    load = plan_load(
        memory_store,
        kiln_resource_id=studio["kiln"],
        program_id=studio["program"],
        window=Window(datetime(2026, 3, 2, 8, tzinfo=UTC), datetime(2026, 3, 3, 8, tzinfo=UTC)),
        actor=ACTOR,
    )
    add_piece_to_load(memory_store, load.id, trimmed(memory_store, studio["ada"], 2), actor=ACTOR)
    grace_piece = trimmed(memory_store, studio["grace"], 1)
    add_piece_to_load(memory_store, load.id, grace_piece, actor=ACTOR)
    # Nothing owed until the firing actually happens and is unloaded.
    assert member_balance_cents(memory_store, studio["ada"]) == 0
    start_load(memory_store, load.id, actor=ACTOR)
    cool_load(memory_store, load.id, actor=ACTOR)
    unload_load(memory_store, load.id, actor=ACTOR, outcomes={grace_piece: "cracked"})
    assert member_balance_cents(memory_store, studio["ada"]) == 500
    # The fee stands even though Grace's piece cracked.
    assert member_balance_cents(memory_store, studio["grace"]) == 250
    charges = list_charges(memory_store, member_id=studio["ada"])
    assert [(c.kind, c.source_type) for c in charges] == [("firing", "kiln_load_item")]
