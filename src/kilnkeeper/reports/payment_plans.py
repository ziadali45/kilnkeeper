"""Payment plans report: live plans, outstanding, overdue instalments."""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.payment_plan_model import list_plans, plan_instalments
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def payment_plans_report(store: Store, *, now: datetime | None = None) -> dict[str, object]:
    moment = now or now_utc()
    by_status = {
        str(row["status"]): int(row["n"])
        for row in store.all("SELECT status, COUNT(*) AS n FROM payment_plans GROUP BY status")
    }
    live = [plan for status in ("active", "defaulted") for plan in list_plans(store, status=status)]
    outstanding = 0
    overdue: list[dict[str, object]] = []
    for plan in live:
        for instalment in plan_instalments(store, plan.id):
            outstanding += instalment.outstanding_cents
            if instalment.status(moment.date()) == "overdue":
                overdue.append(
                    {
                        "plan_id": plan.id,
                        "member_id": plan.member_id,
                        "instalment_id": instalment.id,
                        "seq": instalment.seq,
                        "due_on": instalment.due_on,
                        "outstanding_cents": instalment.outstanding_cents,
                    }
                )
    fees = store.scalar(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM charges"
        " WHERE voided_at IS NULL AND kind = 'late_fee'"
    )
    return {
        "as_of": format_instant(moment),
        "plans_by_status": by_status,
        "live_plans": len(live),
        "outstanding_cents": outstanding,
        "overdue_instalments": overdue,
        "late_fees_charged_cents": fees,
    }
