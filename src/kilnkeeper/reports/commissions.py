"""Commission pipeline: open work, overdue dates and money owed.

Money comes from the same derived view the desk uses
(:func:`kilnkeeper.commission_money.commission_money`), so the
report can never disagree with ``commission money``.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.commission_money import commission_money
from kilnkeeper.commissions import list_commissions
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

OPEN_STATUSES = ("quoted", "accepted", "in_progress", "ready")


def commissions_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    moment = now or now_utc()
    today = moment.date().isoformat()
    rows: list[dict[str, object]] = []
    for status in OPEN_STATUSES:
        for commission in list_commissions(store, status=status, limit=1000):
            money = commission_money(store, commission.id)
            rows.append(
                {
                    "id": commission.id,
                    "title": commission.title,
                    "status": commission.status,
                    "client_member_id": commission.client_member_id,
                    "maker_member_id": commission.maker_member_id,
                    "due_on": commission.due_on,
                    "overdue": bool(commission.due_on and commission.due_on < today),
                    "total_price_cents": commission.total_price_cents,
                    "billed_cents": money.billed_cents,
                    "paid_cents": money.paid_cents,
                    "balance_due_cents": money.balance_due_cents,
                    "refund_due_unpaid_cents": money.refund_due_unpaid_cents,
                }
            )
    rows.sort(key=lambda row: (str(row["due_on"] or "9999-12-31"), int(str(row["id"]))))
    return {
        "report": "commissions",
        "as_of": format_instant(moment),
        "commissions": rows,
        "open_count": len(rows),
        "overdue_count": sum(1 for row in rows if row["overdue"]),
        "balance_due_cents": sum(int(str(row["balance_due_cents"])) for row in rows),
        "refund_due_unpaid_cents": sum(int(str(row["refund_due_unpaid_cents"])) for row in rows),
    }
