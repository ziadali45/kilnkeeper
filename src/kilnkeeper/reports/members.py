"""Member activity: who is using the studio, who has drifted away."""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.errors import ValidationError
from kilnkeeper.pieces import TERMINAL_STATES
from kilnkeeper.reports.period import Period, report_envelope
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def members_report(
    store: Store,
    period: Period,
    *,
    inactive_days: int = 60,
    include_inactive: bool = False,
    limit: int = 50,
    now: datetime | None = None,
) -> dict[str, object]:
    """Per-member activity in period plus the inactive follow-up list.

    Bookings count confirmed/completed/no-show (cancelled excluded);
    charges and payments are non-voided period sums; balance is the
    current derived balance. Last activity is the latest creation
    timestamp across bookings, pieces, charges and payments.
    """
    if inactive_days < 0:
        raise ValidationError("inactive_days must not be negative")
    if not 1 <= limit <= 1000:
        raise ValidationError("limit must be between 1 and 1000")
    moment = now or now_utc()
    bounds: dict[str, object] = {
        "period_start": format_instant(period.start),
        "period_end": format_instant(period.end),
        "include_inactive": 1 if include_inactive else 0,
    }
    terminal = ", ".join(f"'{state}'" for state in TERMINAL_STATES)
    rows = store.all(
        f"""
        SELECT m.id, m.name, m.email, m.status,
          (SELECT COUNT(*) FROM bookings b WHERE b.member_id = m.id
             AND b.status IN ('confirmed', 'completed', 'no_show')
             AND b.starts_at >= :period_start AND b.starts_at < :period_end)
            AS bookings,
          COALESCE((SELECT SUM((julianday(b.ends_at) - julianday(b.starts_at)) * 1440)
             FROM bookings b WHERE b.member_id = m.id
             AND b.status IN ('confirmed', 'completed', 'no_show')
             AND b.starts_at >= :period_start AND b.starts_at < :period_end), 0)
            AS booking_minutes,
          (SELECT COUNT(*) FROM pieces p WHERE p.member_id = m.id
             AND p.created_at >= :period_start AND p.created_at < :period_end)
            AS pieces_created,
          (SELECT COUNT(*) FROM pieces p WHERE p.member_id = m.id
             AND p.state NOT IN ({terminal})) AS pieces_in_progress,
          COALESCE((SELECT SUM(amount_cents) FROM charges c
             WHERE c.member_id = m.id AND c.voided_at IS NULL
             AND c.created_at >= :period_start AND c.created_at < :period_end), 0)
            AS charges_cents,
          COALESCE((SELECT SUM(amount_cents) FROM payments p
             WHERE p.member_id = m.id AND p.voided_at IS NULL
             AND p.created_at >= :period_start AND p.created_at < :period_end), 0)
            AS payments_cents,
          COALESCE((SELECT SUM(amount_cents) FROM charges c
             WHERE c.member_id = m.id AND c.voided_at IS NULL), 0)
          - COALESCE((SELECT SUM(amount_cents) FROM payments p
             WHERE p.member_id = m.id AND p.voided_at IS NULL), 0)
            AS balance_cents,
          (SELECT MAX(ts) FROM (
             SELECT created_at AS ts FROM bookings WHERE member_id = m.id
             UNION ALL SELECT created_at FROM pieces WHERE member_id = m.id
             UNION ALL SELECT created_at FROM charges WHERE member_id = m.id
             UNION ALL SELECT created_at FROM payments WHERE member_id = m.id
          )) AS last_activity
        FROM members m
        WHERE (:include_inactive = 1 OR m.status = 'active')
        ORDER BY last_activity IS NULL, last_activity DESC, m.id
        """,
        bounds,
    )
    kind_rows = store.all(
        """
        SELECT b.member_id, r.kind, COUNT(*) AS n FROM bookings b
        JOIN resources r ON r.id = b.resource_id
        WHERE b.status IN ('confirmed', 'completed', 'no_show')
          AND b.starts_at >= :period_start AND b.starts_at < :period_end
        GROUP BY b.member_id, r.kind
        """,
        bounds,
    )
    by_kind: dict[int, dict[str, int]] = {}
    for row in kind_rows:
        by_kind.setdefault(int(row["member_id"]), {})[str(row["kind"])] = int(row["n"])
    members: list[dict[str, object]] = []
    for row in rows:
        member_id = int(row["id"])
        members.append(
            {
                "member_id": member_id,
                "name": str(row["name"]),
                "email": str(row["email"]),
                "status": str(row["status"]),
                "bookings": int(row["bookings"]),
                "booking_minutes": round(float(row["booking_minutes"])),
                "bookings_by_kind": by_kind.get(member_id, {}),
                "pieces_created": int(row["pieces_created"]),
                "pieces_in_progress": int(row["pieces_in_progress"]),
                "charges_cents": int(row["charges_cents"]),
                "payments_cents": int(row["payments_cents"]),
                "balance_cents": int(row["balance_cents"]),
                "last_activity": row["last_activity"],
            }
        )
    cutoff = format_instant(moment - timedelta(days=inactive_days))
    inactive = [
        member
        for member in members
        if member["status"] == "active"
        and (member["last_activity"] is None or str(member["last_activity"]) <= cutoff)
    ]
    payload = report_envelope("members", period, now=moment)
    payload.update(
        {
            "inactive_days": inactive_days,
            "members": members[:limit],
            "members_total": len(members),
            "inactive": inactive[:limit],
            "inactive_total": len(inactive),
        }
    )
    return payload
