"""Revenue: charged and collected are different answers, labelled so."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.errors import ValidationError
from kilnkeeper.reports.period import Period, report_envelope
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant

GROUPINGS = ("kind", "month", "kind-month")


def revenue_report(
    store: Store,
    period: Period,
    *,
    group_by: str = "kind",
    now: datetime | None = None,
) -> dict[str, object]:
    """Charged (by kind/month) beside collected (by method).

    Voided charges/payments are excluded from both views and reported
    separately, bucketed by ``voided_at`` (when the void happened,
    not when the row was created). Outstanding is a point-in-time
    derived balance, not a period figure, and is labelled as such;
    amounts owed and member credit are reported separately, never
    netted. Months are UTC months of ``created_at``; the studio has
    no configured timezone yet.
    """
    if group_by not in GROUPINGS:
        raise ValidationError(f"group_by must be one of {GROUPINGS}, got {group_by!r}")
    bounds = {
        "period_start": format_instant(period.start),
        "period_end": format_instant(period.end),
    }
    if group_by == "kind":
        select, group = "kind", "kind"
    elif group_by == "month":
        select, group = "strftime('%Y-%m', created_at) AS month", "month"
    else:
        select = "kind, strftime('%Y-%m', created_at) AS month"
        group = "kind, month"
    charged_rows = store.all(
        f"SELECT {select}, COUNT(*) AS n, SUM(amount_cents) AS total FROM charges"
        # On-account gift issuance is a liability sale, not revenue;
        # counting it here and again at redemption double-counts.
        " WHERE voided_at IS NULL AND kind != 'gift_card'"
        " AND created_at >= :period_start"
        f" AND created_at < :period_end GROUP BY {group} ORDER BY {group}",
        bounds,
    )
    charged = [dict(row) for row in charged_rows]
    # Gift redemptions settle charges but collect no new cash (it was
    # collected at issuance), so they are reported apart, never in
    # collected takings.
    collected_rows = store.all(
        "SELECT method, COUNT(*) AS n, SUM(amount_cents) AS total FROM payments"
        " WHERE voided_at IS NULL AND method != 'gift_card'"
        " AND created_at >= :period_start"
        " AND created_at < :period_end GROUP BY method ORDER BY method",
        bounds,
    )
    collected = [dict(row) for row in collected_rows]
    gift_redeemed = store.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS total FROM payments"
        " WHERE voided_at IS NULL AND method = 'gift_card'"
        " AND created_at >= :period_start AND created_at < :period_end",
        bounds,
    )
    gift_issued = store.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS total FROM charges"
        " WHERE voided_at IS NULL AND kind = 'gift_card'"
        " AND created_at >= :period_start AND created_at < :period_end",
        bounds,
    )
    voided_charges = store.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS total FROM charges"
        " WHERE voided_at IS NOT NULL AND voided_at >= :period_start"
        " AND voided_at < :period_end",
        bounds,
    )
    voided_payments = store.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS total FROM payments"
        " WHERE voided_at IS NOT NULL AND voided_at >= :period_start"
        " AND voided_at < :period_end",
        bounds,
    )
    outstanding = store.one(
        """
        SELECT COALESCE(SUM(balance), 0) AS total,
               COALESCE(SUM(CASE WHEN balance > 0 THEN balance ELSE 0 END), 0) AS owing_cents,
               COALESCE(SUM(CASE WHEN balance < 0 THEN -balance ELSE 0 END), 0) AS credit_cents,
               COALESCE(SUM(balance > 0), 0) AS owing
        FROM (
          SELECT m.id,
            COALESCE((SELECT SUM(amount_cents) FROM charges c
                      WHERE c.member_id = m.id AND c.voided_at IS NULL), 0)
            - COALESCE((SELECT SUM(amount_cents) FROM payments p
                        WHERE p.member_id = m.id AND p.voided_at IS NULL), 0)
            AS balance
          FROM members m
        )
        """
    )
    assert voided_charges is not None and voided_payments is not None
    assert outstanding is not None
    payload = report_envelope("revenue", period, now=now)
    payload.update(
        {
            "group_by": group_by,
            "month_basis": "UTC month of created_at",
            "charged": {
                "label": "charged (non-voided charges in period)",
                "rows": charged,
                "total_cents": sum(int(row["total"]) for row in charged),
                "count": sum(int(row["n"]) for row in charged),
            },
            "collected": {
                "label": "collected (non-voided payments in period)",
                "rows": collected,
                "total_cents": sum(int(row["total"]) for row in collected),
                "count": sum(int(row["n"]) for row in collected),
            },
            "gift_redeemed": {
                "label": "gift card redemptions settling charges (not new cash)",
                "count": int(gift_redeemed["n"]) if gift_redeemed else 0,
                "total_cents": int(gift_redeemed["total"]) if gift_redeemed else 0,
            },
            "gift_issued_on_account": {
                "label": "gift cards issued on account (liability, not revenue)",
                "count": int(gift_issued["n"]) if gift_issued else 0,
                "total_cents": int(gift_issued["total"]) if gift_issued else 0,
            },
            "voided": {
                "charges_count": int(voided_charges["n"]),
                "charges_cents": int(voided_charges["total"]),
                "payments_count": int(voided_payments["n"]),
                "payments_cents": int(voided_payments["total"]),
            },
            "outstanding": {
                "label": "outstanding at report time (period-independent)",
                "total_cents": int(outstanding["total"]),
                "owing_cents": int(outstanding["owing_cents"]),
                "credit_cents": int(outstanding["credit_cents"]),
                "members_owing": int(outstanding["owing"]),
            },
        }
    )
    return payload
