"""Firing queue snapshot: what is waiting, how long, and for whom."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.errors import ValidationError
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant


def firing_queue_report(
    store: Store,
    *,
    stale_days: int = 14,
    limit: int = 20,
    now: datetime | None = None,
) -> dict[str, object]:
    if stale_days < 0:
        raise ValidationError("stale_days must not be negative")
    if not 1 <= limit <= 1000:
        raise ValidationError("limit must be between 1 and 1000")
    moment = now or now_utc()
    counts = [
        dict(row)
        for row in store.all(
            "SELECT kind, status, COUNT(*) AS entries,"
            " COALESCE(SUM(pieces.shelf_units), 0) AS units"
            " FROM firing_queue_entries"
            " JOIN pieces ON pieces.id = firing_queue_entries.piece_id"
            " GROUP BY kind, status ORDER BY kind, status"
        )
    ]
    waiting = store.all(
        "SELECT firing_queue_entries.id, firing_queue_entries.piece_id,"
        " firing_queue_entries.kind, firing_queue_entries.priority,"
        " firing_queue_entries.rush_fee_cents, firing_queue_entries.enqueued_at,"
        " pieces.member_id, pieces.shelf_units"
        " FROM firing_queue_entries"
        " JOIN pieces ON pieces.id = firing_queue_entries.piece_id"
        " WHERE firing_queue_entries.status = 'waiting'"
        " ORDER BY firing_queue_entries.enqueued_at, firing_queue_entries.id"
    )
    oldest = []
    for row in waiting[:limit]:
        waited = moment - parse_instant(str(row["enqueued_at"]))
        oldest.append(
            {
                "entry_id": int(row["id"]),
                "piece_id": int(row["piece_id"]),
                "member_id": int(row["member_id"]),
                "kind": str(row["kind"]),
                "priority": int(row["priority"]),
                "shelf_units": int(row["shelf_units"]),
                "wait_days": max(0, waited.days),
                "stale": waited.days >= stale_days,
            }
        )
    kiln_capacity = store.scalar(
        "SELECT COALESCE(SUM(capacity), 0) FROM resources"
        " WHERE kind = 'kiln' AND status = 'in_service'"
    )
    max_capacity = store.scalar(
        "SELECT COALESCE(MAX(capacity), 0) FROM resources"
        " WHERE kind = 'kiln' AND status = 'in_service'"
    )
    concentration: dict[int, int] = {}
    for row in waiting[:50]:
        member_id = int(row["member_id"])
        concentration[member_id] = concentration.get(member_id, 0) + int(row["shelf_units"])
    return {
        "report": "firing-queue",
        "as_of": format_instant(moment),
        "stale_days": stale_days,
        "counts": counts,
        "waiting_entries": len(waiting),
        "waiting_units": sum(int(row["shelf_units"]) for row in waiting),
        "in_service_kiln_capacity": int(kiln_capacity) if isinstance(kiln_capacity, int) else 0,
        "rush_entries": sum(1 for row in waiting if int(row["priority"]) == 2),
        "pending_rush_fee_cents": sum(int(row["rush_fee_cents"]) for row in waiting),
        "oversize_entry_ids": [
            int(row["id"])
            for row in waiting
            if isinstance(max_capacity, int)
            and max_capacity > 0
            and int(row["shelf_units"]) > max_capacity
        ],
        "oldest_waiting": oldest,
        "head_concentration_units_by_member": [
            {"member_id": member_id, "units": units}
            for member_id, units in sorted(concentration.items(), key=lambda item: -item[1])
        ],
    }
