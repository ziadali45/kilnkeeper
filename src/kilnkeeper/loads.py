"""Kiln loads: one firing of one kiln, with the pieces inside it.

Planning a load cross-checks the three things that ruin ware when they
disagree: the program's target temperature against the kiln's rated
maximum, the pieces' lifecycle states against the program kind (unglazed
trimmed ware into bisque, glazed ware into glaze), and the total shelf
units against the kiln's capacity. Adding a piece moves it to the queued
state; unloading moves each piece to its fired state — or to ``cracked``
when the outcome says so. Cancelling a planned load hands every piece
back to its pre-queue state. Unloading charges each piece's owner the
item's firing fee; the fee is for the firing, so it stands whatever the
outcome, and the sourced charge makes a retried unload harmless. A piece
owner's membership firing units are reserved when the piece joins a load
(judged at the load start), released if the piece leaves or the load is
cancelled, and settled at unload; ``fee_cents`` is always the net fee.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from kilnkeeper.allowance import consume_allowance, release_allowance
from kilnkeeper.billing import create_charge
from kilnkeeper.errors import (
    ConflictError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.kiln_maintenance import check_kiln_usable
from kilnkeeper.memberships import coverage
from kilnkeeper.pieces import active_load_id, get_piece, transition_piece
from kilnkeeper.programs import INPUT_STATE, OUTPUT_STATE, QUEUED_STATE, get_program
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.resources import get_resource, maintenance_overlapping
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

STATES = ("planned", "firing", "cooling", "unloaded", "cancelled")
OUTCOMES = ("ok", "cracked", "melted", "underfired")
_LOAD_TRANSITIONS = {
    "planned": ("firing", "cancelled"),
    "firing": ("cooling",),
    "cooling": ("unloaded",),
    "unloaded": (),
    "cancelled": (),
}


@dataclass(frozen=True)
class KilnLoad:
    id: int
    kiln_resource_id: int
    program_id: int
    window: Window
    state: str
    created_by: str
    item_count: int
    used_units: int

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kiln_resource_id": self.kiln_resource_id,
            "program_id": self.program_id,
            "window": self.window.to_dict(),
            "state": self.state,
            "created_by": self.created_by,
            "item_count": self.item_count,
            "used_units": self.used_units,
        }


@dataclass(frozen=True)
class LoadItem:
    id: int
    load_id: int
    piece_id: int
    shelf_units: int
    fee_cents: int
    gross_fee_cents: int
    covered_units: int
    membership_period_id: int | None
    outcome: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "load_id": self.load_id,
            "piece_id": self.piece_id,
            "shelf_units": self.shelf_units,
            "fee_cents": self.fee_cents,
            "gross_fee_cents": self.gross_fee_cents,
            "covered_units": self.covered_units,
            "membership_period_id": self.membership_period_id,
            "outcome": self.outcome,
        }


def _load_from_row(store: Store, row: sqlite3.Row) -> KilnLoad:
    load_id = int(row["id"])
    if "item_count" in set(row.keys()):
        item_count = int(row["item_count"])
        used_units = int(row["used_units"])
    else:
        totals = store.one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(shelf_units), 0) AS units"
            " FROM kiln_load_items WHERE load_id = ?",
            (load_id,),
        )
        item_count = int(totals["n"]) if totals else 0
        used_units = int(totals["units"]) if totals else 0
    return KilnLoad(
        id=load_id,
        kiln_resource_id=int(row["kiln_resource_id"]),
        program_id=int(row["program_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        state=str(row["state"]),
        created_by=str(row["created_by"]),
        item_count=item_count,
        used_units=used_units,
    )


def get_load(store: Store, load_id: int) -> KilnLoad:
    return _load_from_row(store, get_or_404(store, "kiln load", load_id))


def _item_from_row(row: sqlite3.Row) -> LoadItem:
    return LoadItem(
        id=int(row["id"]),
        load_id=int(row["load_id"]),
        piece_id=int(row["piece_id"]),
        shelf_units=int(row["shelf_units"]),
        fee_cents=int(row["fee_cents"]),
        gross_fee_cents=int(row["gross_fee_cents"]),
        covered_units=int(row["covered_units"]),
        membership_period_id=row["membership_period_id"],
        outcome=row["outcome"],
    )


def load_items(store: Store, load_id: int) -> list[LoadItem]:
    get_load(store, load_id)
    rows = store.all("SELECT * FROM kiln_load_items WHERE load_id = ? ORDER BY id", (load_id,))
    return [_item_from_row(row) for row in rows]


def plan_load(
    store: Store,
    *,
    kiln_resource_id: int,
    program_id: int,
    window: Window,
    actor: str,
    maintenance_override_reason: str = "",
) -> KilnLoad:
    actor = require_actor(actor)
    with store.transaction():
        kiln = get_resource(store, kiln_resource_id)
        if kiln.kind != "kiln":
            raise ValidationError(f"resource {kiln_resource_id} is a {kiln.kind}, not a kiln")
        if not kiln.is_bookable:
            raise ConflictError(f"kiln {kiln_resource_id} is {kiln.status}")
        program = get_program(store, program_id)
        if kiln.max_temp_c is not None and program.target_temp_c > kiln.max_temp_c:
            raise ConflictError(
                f"program targets {program.target_temp_c}C but kiln is rated"
                f" for {kiln.max_temp_c}C",
                details={"target_temp_c": program.target_temp_c, "max_temp_c": kiln.max_temp_c},
            )
        if window.minutes < program.estimated_minutes:
            raise ValidationError(
                f"window of {window.minutes} minutes is shorter than the program's"
                f" estimated {program.estimated_minutes} minutes"
            )
        buffered = kiln.buffered(window)
        reach = timedelta(minutes=kiln.setup_minutes + kiln.cleanup_minutes)
        load_rows = store.all(
            "SELECT id, starts_at, ends_at FROM kiln_loads WHERE kiln_resource_id = ?"
            " AND state IN ('planned', 'firing', 'cooling')"
            " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
            (
                kiln_resource_id,
                format_instant(buffered.end + reach),
                format_instant(buffered.start - reach),
            ),
        )
        for row in load_rows:
            other = Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
            if kiln.buffered(other).overlaps(buffered):
                raise ConflictError(
                    "kiln already has a load in that window",
                    details={"load_id": int(row["id"])},
                )
        booking_rows = store.all(
            "SELECT id, starts_at, ends_at FROM bookings WHERE resource_id = ?"
            " AND status = 'confirmed' AND starts_at < ? AND ? < ends_at"
            " ORDER BY starts_at, id",
            (
                kiln_resource_id,
                format_instant(buffered.end + reach),
                format_instant(buffered.start - reach),
            ),
        )
        for row in booking_rows:
            other = Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
            if kiln.buffered(other).overlaps(buffered):
                raise ConflictError(
                    "kiln is booked by a member in that window",
                    details={"booking_id": int(row["id"])},
                )
        blocked = maintenance_overlapping(store, kiln_resource_id, buffered)
        if blocked:
            raise ConflictError(
                "kiln is under maintenance in that window",
                details={"maintenance_id": blocked[0].id, "reason": blocked[0].reason},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO kiln_loads (kiln_resource_id, program_id, starts_at, ends_at,"
            " state, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'planned', ?, ?, ?)",
            (
                kiln_resource_id,
                program_id,
                format_instant(window.start),
                format_instant(window.end),
                actor,
                stamp,
                stamp,
            ),
        )
        load_id = int(cursor.lastrowid or 0)
        # Overdue elements refuse the load; the check runs after the
        # insert so a reasoned override can attach to this load, and
        # a refusal rolls the whole plan back.
        check_kiln_usable(
            store,
            kiln_resource_id,
            load_id=load_id,
            actor=actor,
            override_reason=maintenance_override_reason,
        )
        store.audit(
            actor=actor,
            action="load.planned",
            entity="kiln_load",
            entity_id=load_id,
            detail={"kiln_resource_id": kiln_resource_id, "program_id": program_id},
        )
        return get_load(store, load_id)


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
        return _item_from_row(row)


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


def _set_load_state(store: Store, load: KilnLoad, state: str, *, actor: str) -> KilnLoad:
    if state not in _LOAD_TRANSITIONS[load.state]:
        raise StateTransitionError(
            f"a load in state {load.state!r} cannot move to {state!r}",
            details={"from": load.state, "to": state},
        )
    store.execute(
        "UPDATE kiln_loads SET state = ?, updated_at = ? WHERE id = ?",
        (state, format_instant(now_utc()), load.id),
    )
    store.audit(
        actor=actor,
        action=f"load.{state}",
        entity="kiln_load",
        entity_id=load.id,
        detail={"from": load.state},
    )
    return get_load(store, load.id)


def start_load(
    store: Store, load_id: int, *, actor: str, maintenance_override_reason: str = ""
) -> KilnLoad:
    actor = require_actor(actor)
    with store.transaction():
        load = get_load(store, load_id)
        if load.state == "planned" and load.item_count == 0:
            raise ConflictError("cannot fire an empty kiln load")
        if load.state == "planned":
            check_kiln_usable(
                store,
                load.kiln_resource_id,
                load_id=load.id,
                actor=actor,
                override_reason=maintenance_override_reason,
            )
        return _set_load_state(store, load, "firing", actor=actor)


def cool_load(store: Store, load_id: int, *, actor: str) -> KilnLoad:
    actor = require_actor(actor)
    with store.transaction():
        return _set_load_state(store, get_load(store, load_id), "cooling", actor=actor)


def unload_load(
    store: Store,
    load_id: int,
    *,
    actor: str,
    outcomes: dict[int, str] | None = None,
) -> KilnLoad:
    """Unload a cooled kiln, moving every piece to its post-firing state."""
    actor = require_actor(actor)
    outcomes = outcomes or {}
    for piece_id, outcome in outcomes.items():
        if outcome not in OUTCOMES:
            raise ValidationError(
                f"outcome for piece {piece_id} must be one of {OUTCOMES}, got {outcome!r}"
            )
    with store.transaction():
        load = get_load(store, load_id)
        program = get_program(store, load.program_id)
        items = load_items(store, load_id)
        known = {item.piece_id for item in items}
        unknown = sorted(set(outcomes) - known)
        if unknown:
            raise ValidationError(f"outcomes given for pieces not in the load: {unknown}")
        updated = _set_load_state(store, load, "unloaded", actor=actor)
        for item in items:
            outcome = outcomes.get(item.piece_id, "ok")
            piece = get_piece(store, item.piece_id)
            if piece.state in ("cracked", "discarded"):
                # Legacy data may hold a piece moved by hand before the
                # load-membership guard existed. Record what actually
                # happened instead of wedging the whole unload.
                outcome = "cracked"
                store.execute(
                    "UPDATE kiln_load_items SET outcome = ? WHERE id = ?", (outcome, item.id)
                )
            else:
                store.execute(
                    "UPDATE kiln_load_items SET outcome = ? WHERE id = ?", (outcome, item.id)
                )
                target = (
                    "cracked" if outcome in ("cracked", "melted") else OUTPUT_STATE[program.kind]
                )
                if piece.state != target:
                    transition_piece(
                        store,
                        item.piece_id,
                        target,
                        actor=actor,
                        note=f"load {load_id}: {outcome}",
                        via_load=True,
                    )
            if item.fee_cents > 0:
                owner = get_piece(store, item.piece_id).member_id
                create_charge(
                    store,
                    member_id=owner,
                    kind="firing",
                    amount_cents=item.fee_cents,
                    description=f"{program.kind} firing: {program.name} (load {load_id})",
                    actor=actor,
                    source_type="kiln_load_item",
                    source_id=item.id,
                )
        return updated


def cancel_load(store: Store, load_id: int, *, actor: str) -> KilnLoad:
    actor = require_actor(actor)
    with store.transaction():
        load = get_load(store, load_id)
        program = get_program(store, load.program_id)
        items = load_items(store, load_id)
        updated = _set_load_state(store, load, "cancelled", actor=actor)
        for item in items:
            release_allowance(
                store,
                allowance="firing_units",
                source_type="kiln_load_item",
                source_id=item.id,
                actor=actor,
            )
            transition_piece(
                store, item.piece_id, INPUT_STATE[program.kind], actor=actor, via_load=True
            )
        return updated


def list_loads(
    store: Store,
    *,
    kiln_resource_id: int | None = None,
    state: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[KilnLoad]:
    builder = ClauseBuilder().eq("kiln_resource_id", kiln_resource_id)
    builder.choice("state", state, STATES)
    page, page_params = page_clause(limit, offset)
    sql = (
        "SELECT kiln_loads.*, COUNT(items.id) AS item_count,"
        " COALESCE(SUM(items.shelf_units), 0) AS used_units"
        " FROM kiln_loads LEFT JOIN kiln_load_items items ON items.load_id = kiln_loads.id"
        f"{builder.where()} GROUP BY kiln_loads.id"
        f" ORDER BY kiln_loads.starts_at, kiln_loads.id{page}"
    )
    rows = store.all(sql, [*builder.params, *page_params])
    return [_load_from_row(store, row) for row in rows]
