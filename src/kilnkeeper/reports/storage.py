"""Storage report: occupancy, deposits held, overdue exposure."""

from __future__ import annotations

from datetime import date

from kilnkeeper.storage_assign import list_overdue
from kilnkeeper.store import Store


def storage_report(store: Store, *, as_of: date | None = None) -> dict[str, object]:
    moment = as_of or date.today()
    units = store.all(
        "SELECT kind, status, COUNT(*) AS n FROM storage_units"
        " GROUP BY kind, status ORDER BY kind, status"
    )
    active = store.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(monthly_fee_cents), 0) AS monthly,"
        " COALESCE(SUM(deposit_cents), 0) AS deposits"
        " FROM storage_assignments WHERE status = 'active'"
    )
    expiring = store.all(
        "SELECT a.id, a.unit_id, u.code AS unit_code, a.member_id, a.ends_on"
        " FROM storage_assignments a JOIN storage_units u ON u.id = a.unit_id"
        " WHERE a.status = 'active' AND a.ends_on >= ?"
        " AND a.ends_on <= date(?, '+30 days') ORDER BY a.ends_on, a.id",
        (moment.isoformat(), moment.isoformat()),
    )
    overdue = list_overdue(store, as_of=moment)
    return {
        "as_of": moment.isoformat(),
        "units": [
            {"kind": str(row["kind"]), "status": str(row["status"]), "count": int(row["n"])}
            for row in units
        ],
        "active_assignments": int(active["n"]) if active else 0,
        "monthly_fee_cents": int(active["monthly"]) if active else 0,
        "deposits_held_cents": int(active["deposits"]) if active else 0,
        "expiring_within_30_days": [
            {
                "assignment_id": int(row["id"]),
                "unit_code": str(row["unit_code"]),
                "member_id": int(row["member_id"]),
                "ends_on": str(row["ends_on"]),
            }
            for row in expiring
        ],
        "overdue": overdue,
        "overdue_count": len(overdue),
    }
