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

from kilnkeeper.errors import (
    ConflictError,
    ValidationError,
    require_actor,
)
from kilnkeeper.kiln_maintenance import check_kiln_usable
from kilnkeeper.load_model import OUTCOMES as OUTCOMES  # re-export
from kilnkeeper.load_model import STATES as STATES  # re-export
from kilnkeeper.load_model import KilnLoad as KilnLoad  # re-export
from kilnkeeper.load_model import LoadItem as LoadItem  # re-export
from kilnkeeper.load_model import get_load as get_load  # re-export
from kilnkeeper.load_model import item_from_row as item_from_row  # re-export
from kilnkeeper.load_model import list_loads as list_loads  # re-export
from kilnkeeper.load_model import load_items as load_items  # re-export
from kilnkeeper.programs import get_program
from kilnkeeper.resources import get_resource, maintenance_overlapping
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant
from kilnkeeper.waitlist import expire_waitlist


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


from kilnkeeper.load_lifecycle import cancel_load as cancel_load  # noqa: E402
from kilnkeeper.load_lifecycle import cool_load as cool_load  # noqa: E402
from kilnkeeper.load_lifecycle import start_load as start_load  # noqa: E402
from kilnkeeper.load_lifecycle import unload_load as unload_load  # noqa: E402
