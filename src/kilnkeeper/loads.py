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

from datetime import datetime, timedelta

from kilnkeeper.allowance import release_allowance
from kilnkeeper.billing import create_charge
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.firing_queue import fulfil_load_entries, requeue_load_entries
from kilnkeeper.kiln_maintenance import check_kiln_usable
from kilnkeeper.load_model import _LOAD_TRANSITIONS
from kilnkeeper.load_model import OUTCOMES as OUTCOMES  # re-export
from kilnkeeper.load_model import STATES as STATES  # re-export
from kilnkeeper.load_model import KilnLoad as KilnLoad  # re-export
from kilnkeeper.load_model import LoadItem as LoadItem  # re-export
from kilnkeeper.load_model import get_load as get_load  # re-export
from kilnkeeper.load_model import item_from_row as item_from_row  # re-export
from kilnkeeper.load_model import list_loads as list_loads  # re-export
from kilnkeeper.load_model import load_items as load_items  # re-export
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.programs import INPUT_STATE, OUTPUT_STATE, get_program
from kilnkeeper.resources import get_resource, maintenance_overlapping
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant
from kilnkeeper.waitlist import expire_waitlist, promote_waitlist


def plan_load(
    store: Store,
    *,
    kiln_resource_id: int,
    program_id: int,
    window: Window,
    actor: str,
    maintenance_override_reason: str = "",
    now: datetime | None = None,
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
        # An offered waitlist hold reserves the kiln for its claim
        # window; planning a load over it would make the claim fail.
        expire_waitlist(store, actor=actor, now=now, resource_id=kiln_resource_id)
        hold_rows = store.all(
            "SELECT id, starts_at, ends_at FROM waitlist_entries"
            " WHERE resource_id = ? AND status = 'offered'"
            " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
            (
                kiln_resource_id,
                format_instant(buffered.end + reach),
                format_instant(buffered.start - reach),
            ),
        )
        for row in hold_rows:
            other = Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
            if kiln.buffered(other).overlaps(buffered):
                raise ConflictError(
                    "kiln window is held by an offered waitlist entry",
                    details={"waitlist_entry_id": int(row["id"])},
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
        fulfil_load_entries(store, load_id, actor=actor)
        return updated


def cancel_load(store: Store, load_id: int, *, actor: str, now: datetime | None = None) -> KilnLoad:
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
        requeue_load_entries(store, load_id, actor=actor)
        # The freed kiln window may fit a waiting entry.
        expire_waitlist(store, actor=actor, now=now, resource_id=load.kiln_resource_id)
        promote_waitlist(store, load.kiln_resource_id, actor=actor, now=now)
        return updated
