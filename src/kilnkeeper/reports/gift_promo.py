"""Gift card liability and promotion performance reports.

Gift issuance is a liability, never revenue: these reports keep issued,
redeemed, expired and outstanding amounts separate and never net them
into takings. Promo figures read application snapshots, so editing a
rule never rewrites past performance.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.gift_cards import outstanding_liability_cents
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def gift_cards_report(
    store: Store, *, now: datetime | None = None, expiring_days: int = 30
) -> dict[str, object]:
    moment = now or now_utc()
    by_status = {
        str(row["status"]): int(row["total"])
        for row in store.all("SELECT status, COUNT(*) AS total FROM gift_cards GROUP BY status")
    }
    by_kind = {
        str(row["kind"]): int(row["total"])
        for row in store.all(
            "SELECT kind, COALESCE(SUM(amount_cents), 0) AS total"
            " FROM gift_card_events GROUP BY kind"
        )
    }
    horizon = format_instant(moment + timedelta(days=expiring_days))
    expiring = store.one(
        "SELECT COUNT(*) AS cards, COALESCE(SUM(balance), 0) AS value FROM ("
        " SELECT (SELECT COALESCE(SUM(amount_cents), 0) FROM gift_card_events e"
        " WHERE e.gift_card_id = gc.id) AS balance FROM gift_cards gc"
        " WHERE gc.status = 'active' AND gc.expires_at IS NOT NULL"
        " AND gc.expires_at > ? AND gc.expires_at <= ?)",
        (format_instant(moment), horizon),
    )
    return {
        "outstanding_liability_cents": outstanding_liability_cents(store),
        "cards_by_status": by_status,
        "events_by_kind_cents": by_kind,
        "expiring_within_days": expiring_days,
        "expiring_cards": int(expiring["cards"]) if expiring else 0,
        "expiring_value_cents": int(expiring["value"]) if expiring else 0,
    }


def promo_report(store: Store) -> dict[str, object]:
    rows = store.all(
        "SELECT pa.promo_rule_id, pa.name AS rule_name, COUNT(*) AS applications,"
        " COALESCE(SUM(pa.discount_cents), 0) AS discount_cents,"
        " COALESCE(SUM(CASE WHEN pa.discount_bearer = 'maker'"
        " THEN pa.discount_cents ELSE 0 END), 0) AS maker_share_cents"
        " FROM promo_applications pa WHERE pa.released_at IS NULL"
        " GROUP BY pa.promo_rule_id, pa.name ORDER BY discount_cents DESC"
    )
    released = store.scalar("SELECT COUNT(*) FROM promo_applications WHERE released_at IS NOT NULL")
    return {
        "rules": [
            {
                "promo_rule_id": int(row["promo_rule_id"]),
                "rule_name": str(row["rule_name"]),
                "applications": int(row["applications"]),
                "discount_cents": int(row["discount_cents"]),
                "maker_share_cents": int(row["maker_share_cents"]),
                "studio_share_cents": int(row["discount_cents"]) - int(row["maker_share_cents"]),
            }
            for row in rows
        ],
        "released_applications": int(released) if isinstance(released, int) else 0,
    }
