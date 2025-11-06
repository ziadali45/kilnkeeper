from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ConflictError
from kilnkeeper.firing_queue import enqueue_piece
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.programs import create_program
from kilnkeeper.queue_packing import suggest_loads
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store

ACTOR = "desk"
NOW = datetime(2027, 5, 1, 9, tzinfo=UTC)


def _studio(store: Store) -> dict[str, int]:
    member = create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    kiln = create_resource(
        store, kind="kiln", name="Kiln 1", actor=ACTOR, capacity=4, max_temp_c=1300
    )
    program = create_program(
        store,
        name="Bisque",
        kind="bisque",
        target_temp_c=1000,
        ramp_c_per_hour=200,
        hold_minutes=10,
        cool_minutes=60,
        fee_per_unit_cents=250,
        actor=ACTOR,
    )
    return {"member": member.id, "kiln": kiln.id, "program": program.id}


def _queue(store: Store, member_id: int, units: int, **overrides: object) -> int:
    piece = create_piece(
        store,
        member_id=member_id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=300,
        shelf_units=units,
        actor=ACTOR,
    )
    transition_piece(store, piece.id, "drying", actor=ACTOR)
    transition_piece(store, piece.id, "trimmed", actor=ACTOR)
    kwargs: dict[str, object] = {"kind": "bisque", "actor": ACTOR, "now": NOW}
    kwargs.update(overrides)
    return enqueue_piece(store, piece.id, **kwargs).id  # type: ignore[arg-type]


def test_fit_skip_packing_and_fee_estimate(memory_store: Store) -> None:
    ids = _studio(memory_store)
    first = _queue(memory_store, ids["member"], 3)
    big = _queue(memory_store, ids["member"], 2)
    small = _queue(memory_store, ids["member"], 1, priority="low")
    result = suggest_loads(
        memory_store, kiln_resource_id=ids["kiln"], program_id=ids["program"], now=NOW
    )
    suggestion = result["suggestions"][0]  # type: ignore[index]
    # 3 + 1 fill the kiln; the 2-unit piece is fit-skipped, not blocking.
    assert suggestion["entry_ids"] == [first, small]
    assert suggestion["used_units"] == 4
    assert suggestion["fill_percent"] == 100
    assert suggestion["gross_fee_cents_estimate"] == 1000
    assert suggestion["skipped"] == [
        {
            "entry_id": big,
            "piece_id": suggestion["skipped"][0]["piece_id"],  # type: ignore[index]
            "reason": "does_not_fit_remaining",
        }
    ]
    assert result["pieces_suggested"] == 2


def test_multi_load_chaining_and_oversize(memory_store: Store) -> None:
    ids = _studio(memory_store)
    _queue(memory_store, ids["member"], 4)
    second = _queue(memory_store, ids["member"], 4)
    oversize = _queue(memory_store, ids["member"], 9)
    result = suggest_loads(
        memory_store,
        kiln_resource_id=ids["kiln"],
        program_id=ids["program"],
        max_loads=2,
        now=NOW,
    )
    suggestions = result["suggestions"]  # type: ignore[assignment]
    assert len(suggestions) == 2
    assert suggestions[1]["entry_ids"] == [second]
    assert suggestions[1]["starts_at"] > suggestions[0]["starts_at"]
    reasons = {item["entry_id"]: item["reason"] for item in suggestions[0]["skipped"]}
    assert reasons[oversize] == "too_big_for_kiln"


def test_suggest_refuses_kiln_that_cannot_reach_temperature(memory_store: Store) -> None:
    ids = _studio(memory_store)
    hot = create_program(
        memory_store,
        name="Cone 10",
        kind="bisque",
        target_temp_c=1400,
        ramp_c_per_hour=200,
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="rated"):
        suggest_loads(memory_store, kiln_resource_id=ids["kiln"], program_id=hot.id, now=NOW)
    empty = suggest_loads(
        memory_store,
        kiln_resource_id=ids["kiln"],
        program_id=ids["program"],
        start=NOW + timedelta(days=1),
        now=NOW,
    )
    assert empty["pieces_suggested"] == 0


def test_eta_loads_ahead_and_null_reasons(memory_store: Store) -> None:
    from kilnkeeper.queue_eta import queue_eta

    ids = _studio(memory_store)
    no_program = _queue(memory_store, ids["member"], 1)
    eta = queue_eta(memory_store, no_program, now=NOW)
    assert eta["eta_start"] is None and eta["reason"] == "no_program"
    from kilnkeeper.firing_queue import cancel_entry

    cancel_entry(memory_store, no_program, actor=ACTOR)
    # Capacity 4: two full loads ahead of the target piece.
    _queue(memory_store, ids["member"], 4, preferred_program_id=ids["program"])
    _queue(memory_store, ids["member"], 4, preferred_program_id=ids["program"])
    target = _queue(memory_store, ids["member"], 2, preferred_program_id=ids["program"])
    eta = queue_eta(memory_store, target, now=NOW)
    assert eta["loads_ahead"] == 2
    assert eta["position"] == 3
    assert eta["is_estimate"] is True
    assert eta["eta_start"] > eta["next_free_at"]  # type: ignore[operator]
    assert eta["eta_finish"] > eta["eta_start"]  # type: ignore[operator]
