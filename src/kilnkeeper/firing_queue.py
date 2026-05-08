"""Firing queue: pieces waiting for a kiln load, in a fair order.

A queued piece keeps its input state (``trimmed`` for bisque,
``glazing`` for glaze); the queue row is the waiting record. The
``*_queued`` piece states already mean "inside an active load", so
enqueueing never moves the piece. The queue suggests loads; it
never creates, fills or starts one — a human runs the load
commands, and adding a queued piece to a load assigns its entry.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.pieces import get_piece
from kilnkeeper.programs import INPUT_STATE, get_program
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.queue_model import AGING_DAYS as AGING_DAYS  # re-export
from kilnkeeper.queue_model import KINDS as KINDS  # re-export
from kilnkeeper.queue_model import PRIORITIES as PRIORITIES  # re-export
from kilnkeeper.queue_model import STATUSES as STATUSES  # re-export
from kilnkeeper.queue_model import QueueEntry as QueueEntry  # re-export
from kilnkeeper.queue_model import _from_row
from kilnkeeper.queue_model import get_entry as get_entry  # re-export
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def enqueue_piece(
    store: Store,
    piece_id: int,
    *,
    kind: str,
    actor: str,
    preferred_program_id: int | None = None,
    preferred_kiln_resource_id: int | None = None,
    priority: str = "normal",
    rush_fee_cents: int = 0,
    not_before: datetime | None = None,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> QueueEntry:
    """Queue a piece for its next firing; the piece does not move."""
    actor = require_actor(actor)
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if priority not in PRIORITIES:
        raise ValidationError(f"priority must be one of {PRIORITIES}, got {priority!r}")
    if rush_fee_cents < 0:
        raise ValidationError("rush fee must not be negative")
    if rush_fee_cents and priority != "rush":
        raise ValidationError("a rush fee needs rush priority")
    if priority == "rush" and rush_fee_cents == 0:
        raise ValidationError("rush priority needs a rush fee")
    moment = now or now_utc()
    if expires_at is not None and expires_at <= moment:
        raise ValidationError("queue expiry must be in the future")
    if not_before is not None and expires_at is not None and expires_at <= not_before:
        raise ValidationError("queue expiry must be after not-before")
    with store.transaction():
        piece = get_piece(store, piece_id)
        expected = INPUT_STATE[kind]
        if piece.state != expected:
            raise StateTransitionError(
                f"a {piece.state} piece cannot queue for {kind} firing; it must be {expected}",
                details={"piece_id": piece_id, "state": piece.state, "expected": expected},
            )
        member = get_member(store, piece.member_id)
        if member.status == "left":
            raise ConflictError(
                f"member {member.id} has left; their pieces cannot queue",
                details={"member_id": member.id},
            )
        if preferred_program_id is not None:
            program = get_program(store, preferred_program_id)
            if program.kind != kind:
                raise ValidationError(
                    f"program {program.id} is a {program.kind} program, not {kind}"
                )
        if preferred_kiln_resource_id is not None:
            kiln = get_resource(store, preferred_kiln_resource_id)
            if kiln.kind != "kiln":
                raise ValidationError(f"resource {kiln.id} is a {kiln.kind}, not a kiln")
        live = store.one(
            "SELECT id FROM firing_queue_entries WHERE piece_id = ?"
            " AND status IN ('waiting', 'assigned')",
            (piece_id,),
        )
        if live is not None:
            raise ConflictError(
                f"piece {piece_id} already has live queue entry {int(live['id'])}",
                details={"piece_id": piece_id, "entry_id": int(live["id"])},
            )
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO firing_queue_entries (piece_id, kind,"
            " preferred_program_id, preferred_kiln_resource_id, priority,"
            " rush_fee_cents, enqueued_at, not_before, expires_at,"
            " created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                piece_id,
                kind,
                preferred_program_id,
                preferred_kiln_resource_id,
                PRIORITIES.index(priority),
                rush_fee_cents,
                stamp,
                format_instant(not_before) if not_before else None,
                format_instant(expires_at) if expires_at else None,
                actor,
                stamp,
                stamp,
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="queue.enqueued",
            entity="firing_queue_entry",
            entity_id=entry_id,
            detail={
                "piece_id": piece_id,
                "kind": kind,
                "priority": priority,
                "rush_fee_cents": rush_fee_cents,
            },
        )
        return get_entry(store, entry_id)


def list_entries(
    store: Store,
    *,
    kind: str | None = None,
    status: str | None = None,
    member_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[QueueEntry]:
    builder = ClauseBuilder().choice("kind", kind, KINDS).choice("status", status, STATUSES)
    page, page_params = page_clause(limit, offset)
    join = ""
    if member_id is not None:
        join = " JOIN pieces ON pieces.id = firing_queue_entries.piece_id"
        builder.raw("pieces.member_id = ?", member_id)
    rows = store.all(
        f"SELECT firing_queue_entries.* FROM firing_queue_entries{join}"
        f"{builder.where()} ORDER BY firing_queue_entries.id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def waiting_entries(store: Store, kind: str, *, now: datetime | None = None) -> list[QueueEntry]:
    """Waiting entries of one kind in queue order (aged priority,
    then enqueue time): the order packing and ETA both consume."""
    rows = store.all(
        "SELECT * FROM firing_queue_entries WHERE status = 'waiting' AND kind = ?"
        " ORDER BY enqueued_at, id",
        (kind,),
    )
    entries = [_from_row(row) for row in rows]
    moment = now or now_utc()
    return sorted(
        entries,
        key=lambda entry: (-entry.effective_priority(moment), entry.enqueued_at, entry.id),
    )


def queue_position(store: Store, entry_id: int, *, now: datetime | None = None) -> int | None:
    """1-based place among waiting entries of the same kind.

    Indicative, not a promise: fit-skip packing and preferences
    mean a later entry can legitimately fire first.
    """
    entry = get_entry(store, entry_id)
    if entry.status != "waiting":
        return None
    for position, waiting in enumerate(waiting_entries(store, entry.kind, now=now), start=1):
        if waiting.id == entry_id:
            return position
    return None


def cancel_entry(store: Store, entry_id: int, *, actor: str, reason: str = "") -> QueueEntry:
    """Withdraw a waiting entry; no money has moved, none refunds."""
    actor = require_actor(actor)
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "waiting":
            raise StateTransitionError(
                f"a {entry.status} queue entry cannot be cancelled",
                details={"entry_id": entry_id, "from": entry.status},
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE firing_queue_entries SET status = 'cancelled',"
            " cancelled_at = ?, cancelled_by = ?, cancel_reason = ?,"
            " updated_at = ? WHERE id = ?",
            (stamp, actor, reason.strip(), stamp, entry_id),
        )
        store.audit(
            actor=actor,
            action="queue.cancelled",
            entity="firing_queue_entry",
            entity_id=entry_id,
            detail={"piece_id": entry.piece_id, "reason": reason.strip()},
        )
        return get_entry(store, entry_id)


def expire_entries(store: Store, *, actor: str, now: datetime | None = None) -> list[QueueEntry]:
    """Sweep waiting entries past their expiry; explicit, audited."""
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        rows = store.all(
            "SELECT id FROM firing_queue_entries WHERE status = 'waiting'"
            " AND expires_at IS NOT NULL AND expires_at <= ? ORDER BY id",
            (format_instant(moment),),
        )
        expired = []
        for row in rows:
            entry_id = int(row["id"])
            store.execute(
                "UPDATE firing_queue_entries SET status = 'expired', updated_at = ? WHERE id = ?",
                (format_instant(moment), entry_id),
            )
            store.audit(
                actor=actor,
                action="queue.expired",
                entity="firing_queue_entry",
                entity_id=entry_id,
                detail={},
            )
            expired.append(get_entry(store, entry_id))
        return expired


def live_entry_for_piece(store: Store, piece_id: int) -> QueueEntry | None:
    row = store.one(
        "SELECT * FROM firing_queue_entries WHERE piece_id = ?"
        " AND status IN ('waiting', 'assigned')",
        (piece_id,),
    )
    return None if row is None else _from_row(row)


def assign_entry(store: Store, entry_id: int, *, load_id: int, actor: str) -> QueueEntry:
    """Mark a waiting entry assigned to the load its piece joined."""
    actor = require_actor(actor)
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "waiting":
            raise StateTransitionError(
                f"a {entry.status} queue entry cannot be assigned",
                details={"entry_id": entry_id, "from": entry.status},
            )
        load_row = store.one("SELECT program_id FROM kiln_loads WHERE id = ?", (load_id,))
        if load_row is None:
            raise ConflictError(f"kiln load {load_id} does not exist")
        program = get_program(store, int(load_row["program_id"]))
        if program.kind != entry.kind:
            raise ConflictError(
                f"a {entry.kind} queue entry cannot join a {program.kind} load",
                details={"entry_id": entry_id, "load_id": load_id},
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE firing_queue_entries SET status = 'assigned',"
            " assigned_load_id = ?, assigned_at = ?, updated_at = ? WHERE id = ?",
            (load_id, stamp, stamp, entry_id),
        )
        store.audit(
            actor=actor,
            action="queue.assigned",
            entity="firing_queue_entry",
            entity_id=entry_id,
            detail={"piece_id": entry.piece_id, "load_id": load_id},
        )
        return get_entry(store, entry_id)


def requeue_load_entries(store: Store, load_id: int, *, actor: str) -> int:
    """Assigned entries return to waiting, place preserved: the
    original enqueue time and priority never change."""
    actor = require_actor(actor)
    with store.transaction():
        rows = store.all(
            "SELECT id, piece_id FROM firing_queue_entries"
            " WHERE assigned_load_id = ? AND status = 'assigned' ORDER BY id",
            (load_id,),
        )
        for row in rows:
            store.execute(
                "UPDATE firing_queue_entries SET status = 'waiting',"
                " assigned_load_id = NULL, assigned_at = NULL, updated_at = ?"
                " WHERE id = ?",
                (format_instant(now_utc()), int(row["id"])),
            )
            store.audit(
                actor=actor,
                action="queue.requeued",
                entity="firing_queue_entry",
                entity_id=int(row["id"]),
                detail={"piece_id": int(row["piece_id"]), "load_id": load_id},
            )
        return len(rows)


def fulfil_load_entries(store: Store, load_id: int, *, actor: str) -> int:
    """Unload fulfils assigned entries whatever the piece outcome:
    the firing happened, cracked ware was still fired and charged."""
    actor = require_actor(actor)
    with store.transaction():
        rows = store.all(
            "SELECT id, piece_id FROM firing_queue_entries"
            " WHERE assigned_load_id = ? AND status = 'assigned' ORDER BY id",
            (load_id,),
        )
        stamp = format_instant(now_utc())
        for row in rows:
            store.execute(
                "UPDATE firing_queue_entries SET status = 'fulfilled',"
                " fulfilled_at = ?, updated_at = ? WHERE id = ?",
                (stamp, stamp, int(row["id"])),
            )
            store.audit(
                actor=actor,
                action="queue.fulfilled",
                entity="firing_queue_entry",
                entity_id=int(row["id"]),
                detail={"piece_id": int(row["piece_id"]), "load_id": load_id},
            )
        return len(rows)
