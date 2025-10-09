"""Firing queue: pieces waiting for a kiln load, in a fair order.

A queued piece keeps its input state (``trimmed`` for bisque,
``glazing`` for glaze); the queue row is the waiting record. The
``*_queued`` piece states already mean "inside an active load", so
enqueueing never moves the piece. The queue suggests loads; it
never creates, fills or starts one — a human runs the load
commands, and adding a queued piece to a load assigns its entry.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_instant

KINDS = ("bisque", "glaze")
STATUSES = ("waiting", "assigned", "fulfilled", "cancelled", "expired")
PRIORITIES = ("low", "normal", "rush")
AGING_DAYS = 14


@dataclass(frozen=True)
class QueueEntry:
    id: int
    piece_id: int
    kind: str
    preferred_program_id: int | None
    preferred_kiln_resource_id: int | None
    priority: int
    rush_fee_cents: int
    status: str
    enqueued_at: str
    not_before: str | None
    expires_at: str | None
    assigned_load_id: int | None

    @property
    def priority_name(self) -> str:
        return PRIORITIES[self.priority]

    def effective_priority(self, now: datetime) -> int:
        """Aging: two weeks waiting lifts low/normal one step, so
        rush traffic cannot starve ordinary work forever."""
        waited = now - parse_instant(self.enqueued_at)
        if self.priority < 2 and waited >= timedelta(days=AGING_DAYS):
            return self.priority + 1
        return self.priority

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "piece_id": self.piece_id,
            "kind": self.kind,
            "preferred_program_id": self.preferred_program_id,
            "preferred_kiln_resource_id": self.preferred_kiln_resource_id,
            "priority": self.priority_name,
            "rush_fee_cents": self.rush_fee_cents,
            "status": self.status,
            "enqueued_at": self.enqueued_at,
            "not_before": self.not_before,
            "expires_at": self.expires_at,
            "assigned_load_id": self.assigned_load_id,
        }


def _from_row(row: sqlite3.Row) -> QueueEntry:
    return QueueEntry(
        id=int(row["id"]),
        piece_id=int(row["piece_id"]),
        kind=str(row["kind"]),
        preferred_program_id=row["preferred_program_id"],
        preferred_kiln_resource_id=row["preferred_kiln_resource_id"],
        priority=int(row["priority"]),
        rush_fee_cents=int(row["rush_fee_cents"]),
        status=str(row["status"]),
        enqueued_at=str(row["enqueued_at"]),
        not_before=row["not_before"],
        expires_at=row["expires_at"],
        assigned_load_id=row["assigned_load_id"],
    )


def get_entry(store: Store, entry_id: int) -> QueueEntry:
    return _from_row(get_or_404(store, "firing queue entry", entry_id))
