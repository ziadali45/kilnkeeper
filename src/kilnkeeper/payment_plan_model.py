"""Payment plan records, schedule arithmetic and derived state."""

from __future__ import annotations

import calendar
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from kilnkeeper.errors import ValidationError
from kilnkeeper.money import format_cents
from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

PLAN_STATUSES = ("active", "defaulted", "completed", "cancelled", "superseded")
INTERVALS = ("weekly", "fortnightly", "monthly")


def schedule_dates(first_due: date, count: int, interval: str) -> list[date]:
    """Due dates from the anchor; monthly clamps but never drifts."""
    if interval not in INTERVALS:
        raise ValidationError(f"interval must be one of {INTERVALS}, got {interval!r}")
    if count < 1:
        raise ValidationError("schedule needs at least one instalment")
    dates: list[date] = []
    for index in range(count):
        if interval == "weekly":
            dates.append(first_due + timedelta(days=7 * index))
        elif interval == "fortnightly":
            dates.append(first_due + timedelta(days=14 * index))
        else:
            month_index = first_due.year * 12 + (first_due.month - 1) + index
            year, month_zero = divmod(month_index, 12)
            month = month_zero + 1
            day = min(first_due.day, calendar.monthrange(year, month)[1])
            dates.append(date(year, month, day))
    return dates


def schedule_amounts(financed_cents: int, count: int) -> list[int]:
    """Equal instalments; the remainder lands entirely on the last."""
    if count < 1:
        raise ValidationError("schedule needs at least one instalment")
    if financed_cents < count:
        raise ValidationError("financed amount must give every instalment a cent")
    base, remainder = divmod(financed_cents, count)
    return [base] * (count - 1) + [base + remainder]


@dataclass(frozen=True)
class PaymentPlan:
    id: int
    member_id: int
    status: str
    total_cents: int
    down_payment_cents: int
    instalment_count: int
    interval: str
    first_due_on: str
    grace_days: int
    late_fee_percent: int
    late_fee_cap_cents: int | None
    default_after_missed: int
    supersedes_plan_id: int | None
    superseded_by_plan_id: int | None
    cancel_reason: str

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "total": format_cents(self.total_cents)}


def _plan_from_row(row: sqlite3.Row) -> PaymentPlan:
    return PaymentPlan(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        status=str(row["status"]),
        total_cents=int(row["total_cents"]),
        down_payment_cents=int(row["down_payment_cents"]),
        instalment_count=int(row["instalment_count"]),
        interval=str(row["interval"]),
        first_due_on=str(row["first_due_on"]),
        grace_days=int(row["grace_days"]),
        late_fee_percent=int(row["late_fee_percent"]),
        late_fee_cap_cents=row["late_fee_cap_cents"],
        default_after_missed=int(row["default_after_missed"]),
        supersedes_plan_id=row["supersedes_plan_id"],
        superseded_by_plan_id=row["superseded_by_plan_id"],
        cancel_reason=str(row["cancel_reason"]),
    )


def get_plan(store: Store, plan_id: int) -> PaymentPlan:
    return _plan_from_row(get_or_404(store, "payment plan", plan_id))
