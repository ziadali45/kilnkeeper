"""Kiln efficiency: fill, outcomes and fees from scheduled loads.

Kilnkeeper records scheduled windows, not actual firing start/end or
energy use, so this is planning efficiency — no invented kWh numbers.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.reports.period import Period, percent, report_envelope
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant

OUTCOMES = ("ok", "cracked", "melted", "underfired")

_AGGREGATES = """
  SUM(l.state = 'unloaded') AS loads_unloaded,
  SUM(l.state = 'cancelled') AS loads_cancelled,
  COALESCE(SUM(CASE WHEN l.state = 'unloaded' THEN i.shelf_units END), 0)
    AS shelf_units,
  COUNT(CASE WHEN l.state = 'unloaded' THEN i.id END) AS pieces_fired,
  COALESCE(SUM(CASE WHEN l.state = 'unloaded' THEN i.fee_cents END), 0)
    AS fee_cents,
  SUM(CASE WHEN l.state = 'unloaded' AND i.outcome = 'ok' THEN 1 ELSE 0 END)
    AS outcome_ok,
  SUM(CASE WHEN l.state = 'unloaded' AND i.outcome = 'cracked' THEN 1 ELSE 0 END)
    AS outcome_cracked,
  SUM(CASE WHEN l.state = 'unloaded' AND i.outcome = 'melted' THEN 1 ELSE 0 END)
    AS outcome_melted,
  SUM(CASE WHEN l.state = 'unloaded' AND i.outcome = 'underfired' THEN 1 ELSE 0 END)
    AS outcome_underfired,
  COUNT(CASE WHEN l.state = 'unloaded' AND i.outcome IS NOT NULL THEN 1 END)
    AS outcome_total
"""


def _int(row: dict[str, object], key: str) -> int:
    value = row[key]
    return value if isinstance(value, int) else 0


def _shape(row: dict[str, object], *, capacity: int | None) -> dict[str, object]:
    loads_unloaded = _int(row, "loads_unloaded")
    shelf_units = _int(row, "shelf_units")
    outcome_total = _int(row, "outcome_total")
    outcomes = {}
    for outcome in OUTCOMES:
        count = _int(row, f"outcome_{outcome}")
        outcomes[outcome] = {"count": count, "pct": percent(count, outcome_total)}
    shaped: dict[str, object] = {
        "loads_unloaded": loads_unloaded,
        "loads_cancelled": _int(row, "loads_cancelled"),
        "pieces_fired": _int(row, "pieces_fired"),
        "shelf_units": shelf_units,
        "fill_pct": (percent(shelf_units, capacity * loads_unloaded) if capacity else None),
        "fee_cents": _int(row, "fee_cents"),
        "outcomes": outcomes,
        "outcome_total": outcome_total,
    }
    return shaped


def kilns_report(
    store: Store,
    period: Period,
    *,
    kiln_id: int | None = None,
    program_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Per-kiln and per-program efficiency for loads starting in period."""
    bounds: dict[str, object] = {
        "period_start": format_instant(period.start),
        "period_end": format_instant(period.end),
        "kiln_id": kiln_id,
        "program_id": program_id,
    }
    where = (
        "l.starts_at >= :period_start AND l.starts_at < :period_end"
        " AND (:kiln_id IS NULL OR l.kiln_resource_id = :kiln_id)"
        " AND (:program_id IS NULL OR l.program_id = :program_id)"
    )
    kiln_rows = store.all(
        f"""
        SELECT r.id AS kiln_id, r.name AS kiln_name, r.capacity, {_AGGREGATES}
        FROM kiln_loads l
        JOIN resources r ON r.id = l.kiln_resource_id
        LEFT JOIN kiln_load_items i ON i.load_id = l.id
        WHERE {where}
        GROUP BY r.id, r.name, r.capacity
        ORDER BY r.name, r.id
        """,
        bounds,
    )
    # Load counts above join items, so loads_unloaded counts item rows
    # for loads with pieces; recount loads without the join for truth.
    load_counts = {
        (int(row["kiln_id"]), int(row["program_id"])): (
            int(row["unloaded"]),
            int(row["cancelled"]),
            float(row["duration_sum"] or 0),
        )
        for row in store.all(
            f"""
            SELECT l.kiln_resource_id AS kiln_id, l.program_id,
              SUM(l.state = 'unloaded') AS unloaded,
              SUM(l.state = 'cancelled') AS cancelled,
              COALESCE(SUM(CASE WHEN l.state = 'unloaded'
                THEN (julianday(l.ends_at) - julianday(l.starts_at)) * 1440
                END), 0) AS duration_sum
            FROM kiln_loads l WHERE {where}
            GROUP BY l.kiln_resource_id, l.program_id
            """,
            bounds,
        )
    }
    by_kiln: list[dict[str, object]] = []
    for raw in kiln_rows:
        row = dict(raw)
        kiln_key = _int(row, "kiln_id")
        unloaded = sum(v[0] for (k, _p), v in load_counts.items() if k == kiln_key)
        cancelled = sum(v[1] for (k, _p), v in load_counts.items() if k == kiln_key)
        row["loads_unloaded"] = unloaded
        row["loads_cancelled"] = cancelled
        shaped = _shape(row, capacity=_int(row, "capacity"))
        duration_sum = sum(v[2] for (k, _p), v in load_counts.items() if k == kiln_key)
        shaped.update(
            {
                "kiln_id": kiln_key,
                "kiln_name": str(row["kiln_name"]),
                "capacity": _int(row, "capacity"),
                "mean_scheduled_minutes": (round(duration_sum / unloaded) if unloaded else None),
            }
        )
        by_kiln.append(shaped)
    program_rows = store.all(
        f"""
        SELECT p.id AS program_id, p.name AS program_name, p.kind AS program_kind,
          CAST(CEIL((p.target_temp_c - 20) * 60.0 / p.ramp_c_per_hour)
               + p.hold_minutes + p.cool_minutes AS INTEGER) AS estimated_minutes,
          {_AGGREGATES}
        FROM kiln_loads l
        JOIN firing_programs p ON p.id = l.program_id
        LEFT JOIN kiln_load_items i ON i.load_id = l.id
        WHERE {where}
        GROUP BY p.id, p.name, p.kind, estimated_minutes
        ORDER BY p.name, p.id
        """,
        bounds,
    )
    by_program: list[dict[str, object]] = []
    for raw in program_rows:
        row = dict(raw)
        program_key = _int(row, "program_id")
        row["loads_unloaded"] = sum(v[0] for (_k, p), v in load_counts.items() if p == program_key)
        row["loads_cancelled"] = sum(v[1] for (_k, p), v in load_counts.items() if p == program_key)
        shaped = _shape(row, capacity=None)
        program_unloaded = _int(row, "loads_unloaded")
        program_duration = sum(v[2] for (_k, p), v in load_counts.items() if p == program_key)
        mean_duration = round(program_duration / program_unloaded) if program_unloaded else None
        estimated = _int(row, "estimated_minutes")
        shaped.update(
            {
                "program_id": program_key,
                "program_name": str(row["program_name"]),
                "program_kind": str(row["program_kind"]),
                "estimated_minutes": estimated,
                "mean_scheduled_minutes": mean_duration,
                "mean_overrun_minutes": (
                    mean_duration - estimated if mean_duration is not None else None
                ),
            }
        )
        by_program.append(shaped)
    payload = report_envelope("kilns", period, now=now)
    payload["by_kiln"] = by_kiln
    payload["by_program"] = by_program
    payload["note"] = (
        "scheduled windows only; Kilnkeeper does not record actual firing times or energy use"
    )
    return payload
