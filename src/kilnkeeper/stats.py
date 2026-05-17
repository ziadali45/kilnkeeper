"""Stats: studio metrics as one read-only report.

One half-open window, aggregate SQL, integer counts and cents, ratios
in basis points with ``null`` on a zero denominator. No utilisation
percentage: opening hours are not modelled, so booked and maintenance
minutes are reported raw. No per-member figures; that is the statement
command's job.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from kilnkeeper.errors import ValidationError
from kilnkeeper.pieces import STATES as PIECE_STATES
from kilnkeeper.query import count_rows as _count
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

MEMBER_STATUSES = ("active", "paused", "left")
BOOKING_STATUSES = ("confirmed", "cancelled", "completed", "no_show")
LOAD_STATES = ("planned", "firing", "cooling", "unloaded", "cancelled")
OUTCOMES = ("ok", "cracked", "melted", "underfired")
RESOURCE_KINDS = ("wheel", "kiln", "shelf", "table", "room")


def _grouped(
    store: Store, sql: str, params: tuple[object, ...], keys: tuple[str, ...]
) -> dict[str, int]:
    result = {key: 0 for key in keys}
    for row in store.all(sql, params):
        result[str(row["k"])] = int(row["n"])
    return result


def _bp(numerator: int, denominator: int) -> int | None:
    if denominator == 0:
        return None
    return (2 * numerator * 10_000 + denominator) // (2 * denominator)


def resolve_window(
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    as_of: datetime | None = None,
) -> tuple[datetime, datetime]:
    end = as_of or now_utc()
    if to_date is not None:
        end = datetime.combine(to_date, time.min, tzinfo=timezone.utc)
    if from_date is not None:
        start = datetime.combine(from_date, time.min, tzinfo=timezone.utc)
    else:
        start = end - timedelta(days=30)
    if start >= end:
        raise ValidationError("stats window start must be before its end")
    return start, end


def run_stats(
    store: Store,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    as_of: datetime | None = None,
) -> dict[str, object]:
    start, end = resolve_window(from_date=from_date, to_date=to_date, as_of=as_of)
    lo, hi = format_instant(start), format_instant(end)
    window = (lo, hi)

    members = {
        "by_status": _grouped(
            store,
            "SELECT status AS k, COUNT(*) AS n FROM members GROUP BY status",
            (),
            MEMBER_STATUSES,
        ),
        "joined_in_window": _count(
            store,
            "SELECT COUNT(*) FROM members WHERE created_at >= ? AND created_at < ?",
            window,
        ),
    }
    pieces = {
        "by_state": _grouped(
            store,
            "SELECT state AS k, COUNT(*) AS n FROM pieces GROUP BY state",
            (),
            PIECE_STATES,
        ),
        "created_in_window": _count(
            store,
            "SELECT COUNT(*) FROM pieces WHERE created_at >= ? AND created_at < ?",
            window,
        ),
        "picked_up_in_window": _count(
            store,
            "SELECT COUNT(*) FROM piece_events WHERE to_state = 'picked_up'"
            " AND created_at >= ? AND created_at < ?",
            window,
        ),
        "cracked_or_discarded_in_window": _count(
            store,
            "SELECT COUNT(*) FROM piece_events"
            " WHERE to_state IN ('cracked', 'discarded')"
            " AND created_at >= ? AND created_at < ?",
            window,
        ),
    }
    booking_counts = _grouped(
        store,
        "SELECT status AS k, COUNT(*) AS n FROM bookings"
        " WHERE starts_at >= ? AND starts_at < ? GROUP BY status",
        window,
        BOOKING_STATUSES,
    )
    booked_minutes = {
        kind: _count(
            store,
            "SELECT COALESCE(SUM((julianday(bookings.ends_at)"
            " - julianday(bookings.starts_at)) * 1440 * bookings.quantity), 0)"
            " FROM bookings JOIN resources ON resources.id = bookings.resource_id"
            " WHERE resources.kind = ? AND bookings.status IN ('confirmed', 'completed')"
            " AND bookings.starts_at >= ? AND bookings.starts_at < ?",
            (kind, lo, hi),
        )
        for kind in RESOURCE_KINDS
    }
    bookings = {
        "by_status": booking_counts,
        "booked_minutes_by_kind": booked_minutes,
        "no_show_rate_bp": _bp(
            booking_counts["no_show"], booking_counts["completed"] + booking_counts["no_show"]
        ),
        "cancellation_fee_cents": _count(
            store,
            "SELECT COALESCE(SUM(cancellation_fee_cents), 0) FROM bookings"
            " WHERE starts_at >= ? AND starts_at < ?",
            window,
        ),
    }
    fill = store.one(
        "SELECT COALESCE(SUM(used), 0) AS used,"
        " COALESCE(SUM(capacity), 0) AS capacity FROM ("
        " SELECT resources.capacity AS capacity,"
        "  COALESCE(SUM(items.shelf_units), 0) AS used"
        " FROM kiln_loads JOIN resources ON resources.id = kiln_loads.kiln_resource_id"
        " LEFT JOIN kiln_load_items items ON items.load_id = kiln_loads.id"
        " WHERE kiln_loads.state = 'unloaded'"
        " AND kiln_loads.starts_at >= ? AND kiln_loads.starts_at < ?"
        " GROUP BY kiln_loads.id)",
        window,
    )
    outcomes = _grouped(
        store,
        "SELECT items.outcome AS k, COUNT(*) AS n FROM kiln_load_items items"
        " JOIN kiln_loads loads ON loads.id = items.load_id"
        " WHERE loads.state = 'unloaded' AND items.outcome IS NOT NULL"
        " AND loads.starts_at >= ? AND loads.starts_at < ? GROUP BY items.outcome",
        window,
        OUTCOMES,
    )
    kilns = {
        "loads_by_state": _grouped(
            store,
            "SELECT state AS k, COUNT(*) AS n FROM kiln_loads"
            " WHERE starts_at >= ? AND starts_at < ? GROUP BY state",
            window,
            LOAD_STATES,
        ),
        "mean_fill_bp": _bp(int(fill["used"]) if fill else 0, int(fill["capacity"]) if fill else 0),
        "outcomes": outcomes,
        "crack_rate_bp": _bp(outcomes["cracked"], sum(outcomes.values())),
    }
    charged_by_kind: dict[str, int] = {}
    for row in store.all(
        "SELECT kind AS k, SUM(amount_cents) AS n FROM charges"
        " WHERE voided_at IS NULL AND created_at >= ? AND created_at < ?"
        " GROUP BY kind ORDER BY kind",
        window,
    ):
        charged_by_kind[str(row["k"])] = int(row["n"])
    outstanding = _count(
        store,
        "SELECT (SELECT COALESCE(SUM(amount_cents), 0) FROM charges"
        " WHERE voided_at IS NULL)"
        " - (SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
        " WHERE voided_at IS NULL)",
    )
    balance_counts = store.one(
        "SELECT"
        " SUM(CASE WHEN balance > 0 THEN 1 ELSE 0 END) AS owing,"
        " SUM(CASE WHEN balance < 0 THEN 1 ELSE 0 END) AS in_credit FROM ("
        " SELECT (SELECT COALESCE(SUM(amount_cents), 0) FROM charges"
        "   WHERE charges.member_id = members.id AND voided_at IS NULL)"
        "  - (SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
        "   WHERE payments.member_id = members.id AND voided_at IS NULL)"
        "  AS balance FROM members)"
    )
    billing = {
        "charged_cents_by_kind": charged_by_kind,
        "collected_cents": _count(
            store,
            "SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
            " WHERE voided_at IS NULL AND created_at >= ? AND created_at < ?",
            window,
        ),
        "outstanding_cents": outstanding,
        "members_owing": int(balance_counts["owing"] or 0) if balance_counts else 0,
        "members_in_credit": int(balance_counts["in_credit"] or 0) if balance_counts else 0,
    }
    resources_by_kind: dict[str, dict[str, int]] = {}
    for kind in RESOURCE_KINDS:
        resources_by_kind[kind] = _grouped(
            store,
            "SELECT status AS k, COUNT(*) AS n FROM resources WHERE kind = ? GROUP BY status",
            (kind,),
            ("in_service", "out_of_service", "retired"),
        )
    maintenance_minutes = {
        kind: _count(
            store,
            "SELECT COALESCE(SUM((julianday(MIN(maintenance.ends_at, ?))"
            " - julianday(MAX(maintenance.starts_at, ?))) * 1440), 0)"
            " FROM maintenance_windows maintenance"
            " JOIN resources ON resources.id = maintenance.resource_id"
            " WHERE resources.kind = ?"
            " AND maintenance.starts_at < ? AND ? < maintenance.ends_at",
            (hi, lo, kind, hi, lo),
        )
        for kind in RESOURCE_KINDS
    }
    return {
        "window": {"from": lo, "to": hi},
        "current_state_note": (
            "members.by_status, pieces.by_state, resources.by_kind_status and "
            "billing outstanding/members_owing/members_in_credit are current "
            "state, not as of the window end"
        ),
        "as_of": format_instant(as_of or end),
        "members": members,
        "pieces": pieces,
        "bookings": bookings,
        "kilns": kilns,
        "billing": billing,
        "resources": {
            "by_kind_status": resources_by_kind,
            "maintenance_minutes_by_kind": maintenance_minutes,
        },
    }
