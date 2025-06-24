"""Kiln-duty coverage: a firing kiln wants a technician on shift.

Coverage is reported, not enforced at load-planning time: loads may
be planned before the rota exists, so the doctor and the coverage
report surface gaps instead of blocking the kiln.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

LIVE_LOAD_STATES = ("planned", "firing", "cooling")


def uncovered_loads(
    store: Store, *, now: datetime | None = None, days: int = 7
) -> list[dict[str, object]]:
    """Live kiln loads in the horizon with no technician overlapping."""
    moment = now or now_utc()
    horizon = moment + timedelta(days=days)
    rows = store.all(
        """
        SELECT l.id, l.kiln_resource_id, l.state, l.starts_at, l.ends_at
        FROM kiln_loads l
        WHERE l.state IN ('planned', 'firing', 'cooling')
          AND l.ends_at > ? AND l.starts_at < ?
          AND NOT EXISTS (
            SELECT 1 FROM staff_shifts s
            WHERE s.role = 'technician'
              AND s.status IN ('scheduled', 'completed')
              AND s.starts_at < l.ends_at AND l.starts_at < s.ends_at
          )
        ORDER BY l.starts_at, l.id
        """,
        (format_instant(moment), format_instant(horizon)),
    )
    return [dict(row) for row in rows]


def coverage_report(
    store: Store, *, now: datetime | None = None, days: int = 7
) -> dict[str, object]:
    moment = now or now_utc()
    gaps = uncovered_loads(store, now=moment, days=days)
    live = store.scalar(
        "SELECT COUNT(*) FROM kiln_loads WHERE state IN ('planned', 'firing', 'cooling')"
        " AND ends_at > ? AND starts_at < ?",
        (format_instant(moment), format_instant(moment + timedelta(days=days))),
    )
    return {
        "report": "shift-coverage",
        "as_of": format_instant(moment),
        "horizon_days": days,
        "live_loads": int(live) if isinstance(live, int) else 0,
        "uncovered_loads": gaps,
        "uncovered_count": len(gaps),
    }
