"""Queue ETA estimates: when a waiting piece might fire.

An estimate, labelled as one: the next-free kiln slot considering
active loads and confirmed bookings (buffered), plus simulated
greedy packing of compatible entries ahead in queue order — the
same order suggestions use, so ETA and suggestion never disagree
about who is ahead. Maintenance windows and offered waitlist holds
are not modelled and are listed in ``assumptions``; ``plan_load``
remains the authority on any real window.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.firing_queue import get_entry, queue_position, waiting_entries
from kilnkeeper.pieces import get_piece
from kilnkeeper.programs import get_program
from kilnkeeper.resources import Resource, get_resource, list_resources
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

ASSUMPTIONS = [
    "greedy packing in queue order, fit-skip",
    "maintenance windows and waitlist holds not modelled",
    "membership coverage does not affect timing",
]


def next_free_slot(store: Store, kiln: Resource, *, minutes: int, earliest: datetime) -> datetime:
    """Earliest start at/after ``earliest`` fitting ``minutes`` on
    this kiln without overlapping buffered loads/bookings."""
    busy: list[Window] = []
    for sql, params in (
        (
            "SELECT starts_at, ends_at FROM kiln_loads WHERE kiln_resource_id = ?"
            " AND state IN ('planned', 'firing', 'cooling') AND ends_at > ?"
            " ORDER BY starts_at LIMIT 200",
            (kiln.id, format_instant(earliest)),
        ),
        (
            "SELECT starts_at, ends_at FROM bookings WHERE resource_id = ?"
            " AND status = 'confirmed' AND ends_at > ? ORDER BY starts_at LIMIT 200",
            (kiln.id, format_instant(earliest)),
        ),
    ):
        for row in store.all(sql, params):
            window = Window(
                parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))
            )
            busy.append(kiln.buffered(window))
    candidate = earliest
    duration = timedelta(minutes=minutes)
    for window in sorted(busy, key=lambda item: item.start):
        proposed = kiln.buffered(Window(candidate, candidate + duration))
        if proposed.end <= window.start:
            break
        if proposed.overlaps(window):
            candidate = window.end + timedelta(minutes=kiln.setup_minutes)
    return candidate


def queue_eta(
    store: Store,
    entry_id: int,
    *,
    kiln_resource_id: int | None = None,
    program_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    entry = get_entry(store, entry_id)
    moment = now or now_utc()
    base: dict[str, object] = {
        "entry_id": entry.id,
        "piece_id": entry.piece_id,
        "kind": entry.kind,
        "status": entry.status,
        "position": queue_position(store, entry_id, now=moment),
        "is_estimate": True,
        "assumptions": ASSUMPTIONS,
    }
    if entry.status != "waiting":
        return {**base, "eta_start": None, "eta_finish": None, "reason": "not_waiting"}
    resolved_program = program_id or entry.preferred_program_id
    if resolved_program is None:
        return {**base, "eta_start": None, "eta_finish": None, "reason": "no_program"}
    program = get_program(store, resolved_program)
    kiln: Resource | None = None
    if kiln_resource_id or entry.preferred_kiln_resource_id:
        kiln = get_resource(store, kiln_resource_id or entry.preferred_kiln_resource_id or 0)
    else:
        capable = [
            resource
            for resource in list_resources(store, kind="kiln")
            if resource.is_bookable
            and (resource.max_temp_c is None or resource.max_temp_c >= program.target_temp_c)
            and resource.capacity >= get_piece(store, entry.piece_id).shelf_units
        ]
        kiln = max(capable, key=lambda resource: resource.capacity, default=None)
    if kiln is None:
        return {**base, "eta_start": None, "eta_finish": None, "reason": "no_capable_kiln"}
    earliest = moment
    if entry.not_before is not None:
        earliest = max(earliest, parse_instant(entry.not_before))
    free = next_free_slot(store, kiln, minutes=program.estimated_minutes, earliest=earliest)
    # Simulate packing compatible entries ahead into this kiln.
    loads_ahead = 0
    used = 0
    for waiting in waiting_entries(store, entry.kind, now=moment):
        if waiting.id == entry.id:
            units = get_piece(store, waiting.piece_id).shelf_units
            if used and used + units > kiln.capacity:
                loads_ahead += 1
            break
        if waiting.preferred_program_id not in (None, program.id):
            continue
        if waiting.preferred_kiln_resource_id not in (None, kiln.id):
            continue
        units = get_piece(store, waiting.piece_id).shelf_units
        if units > kiln.capacity:
            continue
        if used + units > kiln.capacity:
            loads_ahead += 1
            used = 0
        used += units
    cycle = program.estimated_minutes + kiln.setup_minutes + kiln.cleanup_minutes
    eta_start = free + timedelta(minutes=loads_ahead * cycle)
    return {
        **base,
        "kiln_resource_id": kiln.id,
        "program_id": program.id,
        "loads_ahead": loads_ahead,
        "next_free_at": format_instant(free),
        "eta_start": format_instant(eta_start),
        "eta_finish": format_instant(eta_start + timedelta(minutes=program.estimated_minutes)),
        "reason": None,
    }
