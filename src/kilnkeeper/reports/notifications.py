"""Notifications snapshot: queue age, failures, opt-outs.

Counts and ages only — no recipients, subjects or bodies.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def notifications_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    moment = now or now_utc()
    counts = [
        dict(row)
        for row in store.all(
            "SELECT kind, status, channel, COUNT(*) AS messages"
            " FROM notification_outbox GROUP BY kind, status, channel"
            " ORDER BY kind, status, channel"
        )
    ]

    def count(sql: str, params: tuple[object, ...] = ()) -> int:
        value = store.scalar(sql, params)
        return value if isinstance(value, int) else 0

    queued_old = count(
        "SELECT COUNT(*) FROM notification_outbox WHERE status = 'queued' AND created_at <= ?",
        (format_instant(moment - timedelta(hours=48)),),
    )
    exported_old = count(
        "SELECT COUNT(*) FROM notification_outbox WHERE status = 'exported' AND exported_at <= ?",
        (format_instant(moment - timedelta(hours=48)),),
    )
    deliveries = [
        dict(row)
        for row in store.all(
            "SELECT outcome, COUNT(*) AS attempts FROM notification_deliveries"
            " GROUP BY outcome ORDER BY outcome"
        )
    ]
    opt_outs = [
        dict(row)
        for row in store.all(
            "SELECT kind, channel, COUNT(*) AS members"
            " FROM member_notification_preferences WHERE opted_out = 1"
            " GROUP BY kind, channel ORDER BY kind, channel"
        )
    ]
    return {
        "report": "notifications",
        "as_of": format_instant(moment),
        "counts": counts,
        "queued_over_48h": queued_old,
        "exported_unmarked_over_48h": exported_old,
        "failed_attempts_at_least_3": count(
            "SELECT COUNT(*) FROM notification_outbox"
            " WHERE status = 'failed' AND attempt_count >= 3"
        ),
        "deliveries": deliveries,
        "opt_outs": opt_outs,
    }
