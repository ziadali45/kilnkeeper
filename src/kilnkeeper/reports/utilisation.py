"""Resource utilisation: booked unit-minutes against availability."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.errors import ValidationError
from kilnkeeper.reports.period import Period, percent, report_envelope
from kilnkeeper.resources import KINDS
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant

# Clipped overlap minutes of [starts_at, ends_at) with the period,
# expressed once so every aggregate clips identically.
_CLIP = (
    "MAX(0, (julianday(MIN({end}, :period_end)) - julianday(MAX({start}, :period_start))) * 1440)"
)


def utilisation_report(
    store: Store,
    period: Period,
    *,
    kind: str | None = None,
    resource_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Booked/no-show/buffer unit-minutes per resource, totals per kind.

    Booked counts confirmed and completed bookings; no-show time is
    reported separately (blocked but unused); cancelled bookings are
    excluded. Buffers are turnaround, not use, so they are reported
    beside booked minutes rather than inside them. Kilns also report
    load count/minutes, never summed into booking minutes.
    """
    if kind is not None and kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    booking_clip = _CLIP.format(start="b.starts_at", end="b.ends_at")
    # SQLite datetime() renders a space separator; normalise back to
    # ISO 'T...Z' so lexical MAX/MIN clipping compares like with like.
    buffered_clip = _CLIP.format(
        start="replace(datetime(b.starts_at, '-' || r.setup_minutes"
        " || ' minutes'), ' ', 'T') || 'Z'",
        end="replace(datetime(b.ends_at, '+' || r.cleanup_minutes || ' minutes'), ' ', 'T') || 'Z'",
    )
    maintenance_clip = _CLIP.format(start="m.starts_at", end="m.ends_at")
    load_clip = _CLIP.format(start="l.starts_at", end="l.ends_at")
    rows = store.all(
        f"""
        SELECT r.id, r.kind, r.name, r.capacity,
          COALESCE((SELECT SUM(b.quantity * {booking_clip}) FROM bookings b
            WHERE b.resource_id = r.id AND b.status IN ('confirmed', 'completed')
              AND b.starts_at < :period_end AND :period_start < b.ends_at), 0)
            AS booked,
          COALESCE((SELECT SUM(b.quantity * {booking_clip}) FROM bookings b
            WHERE b.resource_id = r.id AND b.status = 'no_show'
              AND b.starts_at < :period_end AND :period_start < b.ends_at), 0)
            AS no_show,
          COALESCE((SELECT SUM(b.quantity * ({buffered_clip} - {booking_clip}))
            FROM bookings b
            WHERE b.resource_id = r.id
              AND b.status IN ('confirmed', 'completed', 'no_show')
              AND replace(datetime(b.starts_at, '-' || r.setup_minutes
                    || ' minutes'), ' ', 'T') || 'Z' < :period_end
              AND :period_start < replace(datetime(b.ends_at, '+'
                    || r.cleanup_minutes || ' minutes'), ' ', 'T') || 'Z'), 0)
            AS buffer,
          COALESCE((SELECT SUM({maintenance_clip}) FROM maintenance_windows m
            WHERE m.resource_id = r.id
              AND m.starts_at < :period_end AND :period_start < m.ends_at), 0)
            AS maintenance,
          COALESCE((SELECT COUNT(*) FROM kiln_loads l
            WHERE l.kiln_resource_id = r.id
              AND l.state IN ('firing', 'cooling', 'unloaded')
              AND l.starts_at < :period_end AND :period_start < l.ends_at), 0)
            AS loads,
          COALESCE((SELECT SUM({load_clip}) FROM kiln_loads l
            WHERE l.kiln_resource_id = r.id
              AND l.state IN ('firing', 'cooling', 'unloaded')
              AND l.starts_at < :period_end AND :period_start < l.ends_at), 0)
            AS load_minutes
        FROM resources r
        WHERE (:kind IS NULL OR r.kind = :kind)
          AND (:resource_id IS NULL OR r.id = :resource_id)
        ORDER BY r.kind, r.name, r.id
        """,
        {
            "period_start": format_instant(period.start),
            "period_end": format_instant(period.end),
            "kind": kind,
            "resource_id": resource_id,
        },
    )
    resources: list[dict[str, object]] = []
    for row in rows:
        capacity = int(row["capacity"])
        booked = round(float(row["booked"]))
        maintenance = capacity * round(float(row["maintenance"]))
        available = max(0, capacity * period.minutes - maintenance)
        resources.append(
            {
                "resource_id": int(row["id"]),
                "kind": str(row["kind"]),
                "name": str(row["name"]),
                "capacity": capacity,
                "booked_unit_minutes": booked,
                "no_show_unit_minutes": round(float(row["no_show"])),
                "buffer_unit_minutes": round(float(row["buffer"])),
                "maintenance_unit_minutes": maintenance,
                "available_unit_minutes": available,
                "utilisation_pct": percent(booked, available) if available or not booked else 100.0,
                "loads": int(row["loads"]),
                "load_minutes": round(float(row["load_minutes"])),
            }
        )
    totals: dict[str, dict[str, object]] = {}
    for entry in resources:
        bucket = totals.setdefault(
            str(entry["kind"]),
            {
                "kind": entry["kind"],
                "booked_unit_minutes": 0,
                "no_show_unit_minutes": 0,
                "buffer_unit_minutes": 0,
                "available_unit_minutes": 0,
                "loads": 0,
                "load_minutes": 0,
            },
        )
        for key in (
            "booked_unit_minutes",
            "no_show_unit_minutes",
            "buffer_unit_minutes",
            "available_unit_minutes",
            "loads",
            "load_minutes",
        ):
            bucket_value = bucket[key]
            entry_value = entry[key]
            assert isinstance(bucket_value, int) and isinstance(entry_value, int)
            bucket[key] = bucket_value + entry_value
    for bucket in totals.values():
        booked_total = bucket["booked_unit_minutes"]
        available_total = bucket["available_unit_minutes"]
        assert isinstance(booked_total, int) and isinstance(available_total, int)
        bucket["utilisation_pct"] = percent(booked_total, available_total)
    payload = report_envelope("utilisation", period, now=now)
    payload["resources"] = resources
    payload["totals_by_kind"] = [totals[key] for key in sorted(totals)]
    return payload
