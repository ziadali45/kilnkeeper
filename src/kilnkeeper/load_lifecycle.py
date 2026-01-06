"""Kiln load lifecycle: start, cool, unload, cancel.

Split from :mod:`kilnkeeper.loads` (planning); ``loads`` re-exports
these names. Unloading charges each piece's owner the item fee —
the fee is for the firing, whatever the outcome — and fulfils
firing-queue entries; cancelling hands pieces back and requeues.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.allowance import release_allowance
from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError, require_actor
from kilnkeeper.firing_queue import fulfil_load_entries, requeue_load_entries
from kilnkeeper.kiln_maintenance import check_kiln_usable
from kilnkeeper.load_model import _LOAD_TRANSITIONS, OUTCOMES, KilnLoad, get_load, load_items
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.programs import INPUT_STATE, OUTPUT_STATE, get_program
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc
from kilnkeeper.waitlist import expire_waitlist, promote_waitlist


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
