"""Adding and removing pieces in a planned kiln load.

Adding a piece checks its lifecycle state against the program kind and
the kiln's remaining shelf capacity, snapshots the firing fee (net of
any membership firing-unit coverage, reserved at add time), and moves
the piece to its queued state. Removing releases the reservation and
hands the piece back to its pre-queue state.
"""

from __future__ import annotations

from kilnkeeper.allowance import consume_allowance, release_allowance
from kilnkeeper.errors import (
    ConflictError,
    NotFoundError,
    StateTransitionError,
    require_actor,
)
from kilnkeeper.loads import LoadItem, get_load, item_from_row
from kilnkeeper.memberships import coverage
from kilnkeeper.pieces import active_load_id, get_piece, transition_piece
from kilnkeeper.programs import INPUT_STATE, QUEUED_STATE, get_program
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store


def add_piece_to_load(store: Store, load_id: int, piece_id: int, *, actor: str) -> LoadItem:
    actor = require_actor(actor)
    with store.transaction():
        load = get_load(store, load_id)
        if load.state != "planned":
            raise ConflictError(f"load {load_id} is {load.state}; pieces can only join a plan")
        program = get_program(store, load.program_id)
        kiln = get_resource(store, load.kiln_resource_id)
        piece = get_piece(store, piece_id)
        holding = active_load_id(store, piece_id)
        if holding is not None:
            raise ConflictError(
                f"piece {piece_id} is already in kiln load {holding}",
                details={"piece_id": piece_id, "load_id": holding},
            )
        expected = INPUT_STATE[program.kind]
        if piece.state != expected:
            raise StateTransitionError(
                f"a {program.kind} load accepts pieces in state {expected!r},"
                f" piece {piece_id} is {piece.state!r}",
                details={"piece_id": piece_id, "state": piece.state, "expected": expected},
            )
        if load.used_units + piece.shelf_units > kiln.capacity:
            raise ConflictError(
                "kiln capacity would be exceeded",
                details={
                    "capacity": kiln.capacity,
                    "used_units": load.used_units,
                    "piece_units": piece.shelf_units,
                },
            )
        gross_fee = program.fee_per_unit_cents * piece.shelf_units
        period, covered_units = coverage(
            store,
            member_id=piece.member_id,
            instant=load.window.start,
            allowance="firing_units",
            wanted=piece.shelf_units,
        )
        fee = program.fee_per_unit_cents * (piece.shelf_units - covered_units)
        cursor = store.execute(
            "INSERT INTO kiln_load_items (load_id, piece_id, shelf_units, fee_cents,"
            " gross_fee_cents, covered_units, membership_period_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                load_id,
                piece_id,
                piece.shelf_units,
                fee,
                gross_fee,
                covered_units,
                period.id if period is not None and covered_units > 0 else None,
            ),
        )
        item_id = int(cursor.lastrowid or 0)
        if period is not None and covered_units > 0:
            consume_allowance(
                store,
                period_id=period.id,
                allowance="firing_units",
                amount=covered_units,
                source_type="kiln_load_item",
                source_id=item_id,
                actor=actor,
            )
        transition_piece(store, piece_id, QUEUED_STATE[program.kind], actor=actor, via_load=True)
        store.audit(
            actor=actor,
            action="load.piece_added",
            entity="kiln_load",
            entity_id=load_id,
            detail={
                "piece_id": piece_id,
                "fee_cents": fee,
                "gross_fee_cents": gross_fee,
                "covered_units": covered_units,
            },
        )
        row = store.one("SELECT * FROM kiln_load_items WHERE id = ?", (item_id,))
        assert row is not None  # just inserted in this transaction
        return item_from_row(row)


def remove_piece_from_load(store: Store, load_id: int, piece_id: int, *, actor: str) -> None:
    actor = require_actor(actor)
    with store.transaction():
        load = get_load(store, load_id)
        if load.state != "planned":
            raise ConflictError(f"load {load_id} is {load.state}; pieces are locked in")
        item = store.one(
            "SELECT id FROM kiln_load_items WHERE load_id = ? AND piece_id = ?",
            (load_id, piece_id),
        )
        if item is None:
            raise NotFoundError(
                f"piece {piece_id} is not in load {load_id}",
                details={"load_id": load_id, "piece_id": piece_id},
            )
        program = get_program(store, load.program_id)
        release_allowance(
            store,
            allowance="firing_units",
            source_type="kiln_load_item",
            source_id=int(item["id"]),
            actor=actor,
        )
        store.execute("DELETE FROM kiln_load_items WHERE id = ?", (int(item["id"]),))
        transition_piece(store, piece_id, INPUT_STATE[program.kind], actor=actor, via_load=True)
        store.audit(
            actor=actor,
            action="load.piece_removed",
            entity="kiln_load",
            entity_id=load_id,
            detail={"piece_id": piece_id},
        )
