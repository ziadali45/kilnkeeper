"""Tools report: catalogue state, overdue loans, deposits held."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant
from kilnkeeper.tool_model import get_loan
from kilnkeeper.tool_return import overdue_fee_cents


def tools_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    moment = now or now_utc()
    by_status = {
        str(row["status"]): int(row["n"])
        for row in store.all("SELECT status, COUNT(*) AS n FROM tools GROUP BY status")
    }
    by_category = {
        str(row["category"]): int(row["n"])
        for row in store.all("SELECT category, COUNT(*) AS n FROM tools GROUP BY category")
    }
    open_rows = store.all(
        "SELECT l.id, l.member_id, l.due_at, l.deposit_cents, t.code AS tool_code"
        " FROM tool_loans l JOIN tools t ON t.id = l.tool_id"
        " WHERE l.status = 'open' ORDER BY l.due_at, l.id"
    )
    overdue: list[dict[str, object]] = []
    deposits_held = 0
    for row in open_rows:
        deposits_held += int(row["deposit_cents"])
        if parse_instant(str(row["due_at"])) < moment:
            days, fee = overdue_fee_cents(get_loan(store, int(row["id"])), moment)
            overdue.append(
                {
                    "loan_id": int(row["id"]),
                    "tool_code": str(row["tool_code"]),
                    "member_id": int(row["member_id"]),
                    "due_at": str(row["due_at"]),
                    "days_overdue": days,
                    "accrued_fee_cents": fee,
                }
            )
    fees = {
        str(row["source_type"]): int(row["total"])
        for row in store.all(
            "SELECT source_type, SUM(amount_cents) AS total FROM charges"
            " WHERE voided_at IS NULL AND source_type IN"
            " ('tool_loan_overdue', 'tool_loan_damage', 'tool_loan_lost')"
            " GROUP BY source_type"
        )
    }
    return {
        "as_of": format_instant(moment),
        "tools_by_status": by_status,
        "tools_by_category": by_category,
        "open_loans": len(open_rows),
        "overdue_loans": overdue,
        "deposits_held_cents": deposits_held,
        "fees_by_source_cents": fees,
    }
