"""Load packing suggestions from the firing queue (read-only).

Greedy in queue order with fit-skip: a piece that does not fit the
remaining shelf units is skipped for this load and scanning
continues, with the reason reported. Greedy is deliberate — it is
explainable at the desk, and optimal bin-packing would routinely
jump the queue, which is a fairness bug here even when it is a
packing win. A suggestion writes, audits and reserves nothing; a
human runs the printed load commands, and ``plan_load`` re-checks
the window for real.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.firing_queue import QueueEntry, waiting_entries
from kilnkeeper.members import get_member
from kilnkeeper.pieces import get_piece
from kilnkeeper.programs import INPUT_STATE, get_program
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant


def _skip_reason(
    store: Store,
    entry: QueueEntry,
    *,
    kiln_id: int,
    program_id: int,
    capacity: int,
    start: datetime,
) -> str | None:
    if entry.preferred_program_id not in (None, program_id):
        return "program_preference"
    if entry.preferred_kiln_resource_id not in (None, kiln_id):
        return "kiln_preference"
    if entry.not_before is not None and parse_instant(entry.not_before) > start:
        return "not_before"
    if entry.expires_at is not None and parse_instant(entry.expires_at) <= start:
        return "expired"
    piece = get_piece(store, entry.piece_id)
    if piece.state != INPUT_STATE[entry.kind]:
        return "stale_state"
    if get_member(store, piece.member_id).status == "left":
        return "member_left"
    if piece.shelf_units > capacity:
        return "too_big_for_kiln"
    return None


def suggest_loads(
    store: Store,
    *,
    kiln_resource_id: int,
    program_id: int,
    start: datetime | None = None,
    max_loads: int = 1,
    now: datetime | None = None,
) -> dict[str, object]:
    """Propose up to ``max_loads`` chained loads for one kiln/program."""
    if max_loads < 1:
        raise ValidationError("max loads must be at least 1")
    kiln = get_resource(store, kiln_resource_id)
    if kiln.kind != "kiln":
        raise ValidationError(f"resource {kiln_resource_id} is a {kiln.kind}, not a kiln")
    if not kiln.is_bookable:
        raise ConflictError(f"kiln {kiln_resource_id} is {kiln.status}")
    program = get_program(store, program_id)
    if kiln.max_temp_c is not None and program.target_temp_c > kiln.max_temp_c:
        raise ConflictError(
            f"program targets {program.target_temp_c}C but kiln is rated for {kiln.max_temp_c}C",
            details={"target_temp_c": program.target_temp_c, "max_temp_c": kiln.max_temp_c},
        )
    moment = now or now_utc()
    window_start = start or moment
    remaining = waiting_entries(store, program.kind, now=moment)
    suggestions: list[dict[str, object]] = []
    pieces_suggested = 0
    for _ in range(max_loads):
        used = 0
        chosen: list[QueueEntry] = []
        skipped: list[dict[str, object]] = []
        leftover: list[QueueEntry] = []
        for entry in remaining:
            reason = _skip_reason(
                store,
                entry,
                kiln_id=kiln.id,
                program_id=program.id,
                capacity=kiln.capacity,
                start=window_start,
            )
            units = get_piece(store, entry.piece_id).shelf_units
            if reason is None and used + units > kiln.capacity:
                reason = "does_not_fit_remaining"
            if reason is not None:
                skipped.append({"entry_id": entry.id, "piece_id": entry.piece_id, "reason": reason})
                leftover.append(entry)
                continue
            chosen.append(entry)
            used += units
        rush_total = sum(entry.rush_fee_cents for entry in chosen)
        window_end = window_start + timedelta(minutes=program.estimated_minutes)
        suggestions.append(
            {
                "kiln_resource_id": kiln.id,
                "program_id": program.id,
                "starts_at": format_instant(window_start),
                "ends_at": format_instant(window_end),
                "window_is_proposal": True,
                "entry_ids": [entry.id for entry in chosen],
                "piece_ids": [entry.piece_id for entry in chosen],
                "used_units": used,
                "capacity": kiln.capacity,
                "leftover_units": kiln.capacity - used,
                "fill_percent": (100 * used // kiln.capacity) if kiln.capacity else 0,
                "gross_fee_cents_estimate": program.fee_per_unit_cents * used + rush_total,
                "rush_fee_cents_total": rush_total,
                "skipped": skipped,
                "next_commands": [
                    f"kilnkeeper load plan --kiln {kiln.id} --program {program.id}"
                    f" --start {format_instant(window_start)}"
                    f" --end {format_instant(window_end)} --actor ACTOR",
                    *(
                        f"kilnkeeper load add-piece LOAD_ID {entry.piece_id} --actor ACTOR"
                        for entry in chosen
                    ),
                ],
            }
        )
        pieces_suggested += len(chosen)
        remaining = leftover
        window_start = window_end + timedelta(minutes=kiln.setup_minutes + kiln.cleanup_minutes)
        if not chosen:
            break
    return {
        "kiln_resource_id": kiln.id,
        "program_id": program.id,
        "kind": program.kind,
        "suggestions": suggestions,
        "pieces_suggested": pieces_suggested,
    }
