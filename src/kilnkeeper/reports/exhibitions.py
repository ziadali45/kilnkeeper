"""Exhibition summary: entries, sales, commission and fees per show."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def exhibitions_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    moment = now or now_utc()
    rows = store.all(
        """
        SELECT e.id, e.name, e.status, e.starts_at, e.ends_at,
          (SELECT COUNT(*) FROM exhibition_entries en
            WHERE en.exhibition_id = e.id) AS entries,
          (SELECT COUNT(*) FROM exhibition_entries en
            WHERE en.exhibition_id = e.id AND en.status = 'accepted') AS accepted,
          (SELECT COUNT(*) FROM exhibition_entries en
            WHERE en.exhibition_id = e.id AND en.status = 'sold') AS sold,
          (SELECT COALESCE(SUM(s.price_cents), 0) FROM exhibition_sales s
            JOIN exhibition_entries en ON en.id = s.entry_id
            WHERE en.exhibition_id = e.id AND s.returned_at IS NULL) AS gross_cents,
          (SELECT COALESCE(SUM(s.commission_cents), 0) FROM exhibition_sales s
            JOIN exhibition_entries en ON en.id = s.entry_id
            WHERE en.exhibition_id = e.id AND s.returned_at IS NULL) AS commission_cents,
          (SELECT COALESCE(SUM(s.owed_cents), 0) FROM exhibition_sales s
            JOIN exhibition_entries en ON en.id = s.entry_id
            WHERE en.exhibition_id = e.id AND s.payout_status = 'owed'
              AND s.returned_at IS NULL) AS owed_cents,
          (SELECT COALESCE(SUM(c.amount_cents), 0) FROM charges c
            JOIN exhibition_entries en ON en.id = c.source_id
            WHERE c.source_type IN ('exhibition_entry', 'exhibition_entry_refund')
              AND c.voided_at IS NULL AND en.exhibition_id = e.id) AS fees_cents
        FROM exhibitions e ORDER BY e.starts_at, e.id
        """
    )
    shows = [dict(row) for row in rows]
    return {
        "report": "exhibitions",
        "as_of": format_instant(moment),
        "exhibitions": shows,
        "open_count": sum(1 for show in shows if show["status"] == "open"),
        "gross_cents": sum(int(str(show["gross_cents"])) for show in shows),
        "commission_cents": sum(int(str(show["commission_cents"])) for show in shows),
        "maker_owed_cents": sum(int(str(show["owed_cents"])) for show in shows),
        "entry_fees_cents": sum(int(str(show["fees_cents"])) for show in shows),
    }
