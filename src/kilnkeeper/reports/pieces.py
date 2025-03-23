"""Piece aging: where work is stuck, and what needs a phone call."""

from __future__ import annotations

import statistics
from datetime import datetime
from typing import TypedDict

from kilnkeeper.errors import ValidationError
from kilnkeeper.pieces import STATES, TERMINAL_STATES
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

BUCKETS = ((0, 7), (8, 14), (15, 30), (31, 60), (61, None))


class _PieceAge(TypedDict):
    piece_id: int
    title: str
    state: str
    member_id: int
    member_name: str
    member_email: str
    age_days: int
    since: str


def pieces_report(
    store: Store,
    *,
    as_of: datetime | None = None,
    member_id: int | None = None,
    stale_days: int = 14,
    limit: int = 20,
    now: datetime | None = None,
) -> dict[str, object]:
    """Per-state aging from the latest piece event, plus action lists.

    Age is whole days in the current state at ``as_of``. Terminal
    states are counted per state but excluded from buckets and action
    lists. The stale-ready list is the pickup phone-call list; the
    over-60-days working list is likely abandoned work.
    """
    if stale_days < 0:
        raise ValidationError("stale_days must not be negative")
    if not 1 <= limit <= 1000:
        raise ValidationError("limit must be between 1 and 1000")
    moment = as_of or now or now_utc()
    rows = store.all(
        """
        SELECT p.id, p.title, p.member_id, m.name AS member_name,
               m.email AS member_email,
               COALESCE((SELECT e.to_state FROM piece_events e
                         WHERE e.piece_id = p.id AND e.created_at <= :as_of
                         ORDER BY e.created_at DESC, e.id DESC LIMIT 1),
                        p.state) AS state,
               COALESCE((SELECT MAX(e.created_at) FROM piece_events e
                         WHERE e.piece_id = p.id AND e.created_at <= :as_of),
                        p.created_at) AS since
        FROM pieces p JOIN members m ON m.id = p.member_id
        WHERE p.created_at <= :as_of
          AND (:member_id IS NULL OR p.member_id = :member_id)
        ORDER BY p.id
        """,
        {"as_of": format_instant(moment), "member_id": member_id},
    )
    pieces: list[_PieceAge] = []
    for row in rows:
        since = datetime.fromisoformat(str(row["since"]).replace("Z", "+00:00"))
        age_days = max(0, int((moment - since).total_seconds()) // 86_400)
        pieces.append(
            {
                "piece_id": int(row["id"]),
                "title": str(row["title"]),
                "state": str(row["state"]),
                "member_id": int(row["member_id"]),
                "member_name": str(row["member_name"]),
                "member_email": str(row["member_email"]),
                "age_days": age_days,
                "since": str(row["since"]),
            }
        )
    by_state: list[dict[str, object]] = []
    for state in STATES:
        ages = [p["age_days"] for p in pieces if p["state"] == state]
        by_state.append(
            {
                "state": state,
                "count": len(ages),
                "median_age_days": statistics.median(ages) if ages else None,
                "max_age_days": max(ages) if ages else None,
            }
        )
    buckets = []
    for low, high in BUCKETS:
        label = f"{low}-{high}" if high is not None else f"{low}+"
        count = sum(
            1
            for p in pieces
            if p["state"] not in TERMINAL_STATES
            and p["age_days"] >= low
            and (high is None or p["age_days"] <= high)
        )
        buckets.append({"bucket": label, "count": count})
    stale_ready = sorted(
        (p for p in pieces if p["state"] == "ready" and p["age_days"] > stale_days),
        key=lambda p: (-p["age_days"], p["piece_id"]),
    )
    long_working = sorted(
        (
            p
            for p in pieces
            if p["state"] not in TERMINAL_STATES and p["state"] != "ready" and p["age_days"] > 60
        ),
        key=lambda p: (-p["age_days"], p["piece_id"]),
    )
    return {
        "report": "pieces",
        "as_of": format_instant(moment),
        "generated_at": format_instant(now or now_utc()),
        "stale_days": stale_days,
        "by_state": by_state,
        "buckets": buckets,
        "stale_ready": stale_ready[:limit],
        "stale_ready_total": len(stale_ready),
        "long_working": long_working[:limit],
        "long_working_total": len(long_working),
    }
