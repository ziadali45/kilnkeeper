"""Kiln-duty coverage: a firing kiln wants a technician on shift.

Coverage is reported, not enforced at load-planning time: loads may
be planned before the rota exists, so the doctor and the coverage
report surface gaps instead of blocking the kiln. Coverage is
measured in minutes: a one-minute overlap with a ten-hour firing
is a gap of 599 minutes, not cover, so each live load reports how
many of its minutes have a technician on shift (union of overlaps,
never double-counted) and how many do not.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.errors import ValidationError
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant

LIVE_LOAD_STATES = ("planned", "firing", "cooling")


def _covered_minutes(
    load_start: datetime, load_end: datetime, shifts: list[tuple[datetime, datetime]]
) -> int:
    """Union of technician overlaps clipped to the load window."""
    spans = sorted(
        (max(start, load_start), min(end, load_end))
        for start, end in shifts
        if start < load_end and load_start < end
    )
    total = 0
    cursor: datetime | None = None
    span_end: datetime | None = None
    for start, end in spans:
        if cursor is None or span_end is None or start > span_end:
            if cursor is not None and span_end is not None:
                total += int((span_end - cursor).total_seconds()) // 60
            cursor, span_end = start, end
        else:
            span_end = max(span_end, end)
    if cursor is not None and span_end is not None:
        total += int((span_end - cursor).total_seconds()) // 60
    return total


def uncovered_loads(
    store: Store, *, now: datetime | None = None, days: int = 7
) -> list[dict[str, object]]:
    """Live kiln loads in the horizon not fully covered by technicians.

    Each row carries load_minutes, covered_minutes and
    uncovered_minutes so a partial rota reads as partial.
    """
    if not 1 <= days <= 366:
        raise ValidationError("days must be between 1 and 366")
    moment = now or now_utc()
    horizon = moment + timedelta(days=days)
    loads = store.all(
        "SELECT id, kiln_resource_id, state, starts_at, ends_at FROM kiln_loads"
        " WHERE state IN ('planned', 'firing', 'cooling')"
        " AND ends_at > ? AND starts_at < ? ORDER BY starts_at, id",
        (format_instant(moment), format_instant(horizon)),
    )
    if not loads:
        return []
    shifts = [
        (parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
        for row in store.all(
            "SELECT staff_shifts.starts_at, staff_shifts.ends_at FROM staff_shifts"
            " JOIN staff ON staff.id = staff_shifts.staff_id AND staff.status = 'active'"
            " WHERE staff_shifts.role = 'technician'"
            " AND staff_shifts.status IN ('scheduled', 'completed')"
            " AND staff_shifts.ends_at > ? AND staff_shifts.starts_at < ?",
            (
                min(str(row["starts_at"]) for row in loads),
                max(str(row["ends_at"]) for row in loads),
            ),
        )
    ]
    gaps: list[dict[str, object]] = []
    for row in loads:
        start = parse_instant(str(row["starts_at"]))
        end = parse_instant(str(row["ends_at"]))
        load_minutes = int((end - start).total_seconds()) // 60
        covered = _covered_minutes(start, end, shifts)
        if covered < load_minutes:
            gaps.append(
                {
                    **dict(row),
                    "load_minutes": load_minutes,
                    "covered_minutes": covered,
                    "uncovered_minutes": load_minutes - covered,
                }
            )
    return gaps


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
    live_count = int(live) if isinstance(live, int) else 0
    return {
        "report": "shift-coverage",
        "as_of": format_instant(moment),
        "horizon_days": days,
        "live_loads": live_count,
        "fully_covered_loads": live_count - len(gaps),
        "uncovered_loads": gaps,
        "uncovered_count": len(gaps),
        "uncovered_minutes": sum(int(str(gap["uncovered_minutes"])) for gap in gaps),
    }
