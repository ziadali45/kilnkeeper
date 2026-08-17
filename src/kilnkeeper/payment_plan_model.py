"""Payment plan records, schedule arithmetic and derived state."""

from __future__ import annotations

import calendar
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from kilnkeeper.errors import ValidationError
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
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


def list_plans(
    store: Store,
    *,
    member_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[PaymentPlan]:
    builder = ClauseBuilder().eq("member_id", member_id)
    builder.choice("status", status, PLAN_STATUSES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM payment_plans{builder.where()} ORDER BY id{page}",
        [*builder.params, *page_params],
    )
    return [_plan_from_row(row) for row in rows]


def live_plan_for_member(store: Store, member_id: int) -> PaymentPlan | None:
    row = store.one(
        "SELECT * FROM payment_plans WHERE member_id = ? AND status IN ('active', 'defaulted')",
        (member_id,),
    )
    return None if row is None else _plan_from_row(row)


@dataclass(frozen=True)
class Instalment:
    id: int
    plan_id: int
    seq: int
    kind: str
    due_on: str
    amount_cents: int
    late_fee_cents: int
    late_fee_waived: bool
    paid_cents: int
    grace_days: int
    cancelled_at: str | None

    @property
    def amount_due_cents(self) -> int:
        return self.amount_cents + (0 if self.late_fee_waived else self.late_fee_cents)

    @property
    def outstanding_cents(self) -> int:
        return max(self.amount_due_cents - self.paid_cents, 0)

    def status(self, as_of: date) -> str:
        if self.cancelled_at is not None:
            return "cancelled"
        if self.outstanding_cents == 0:
            return "paid"
        if as_of > date.fromisoformat(self.due_on) + timedelta(days=self.grace_days):
            return "overdue"
        return "partial" if self.paid_cents > 0 else "pending"

    def to_dict(self, as_of: date) -> dict[str, object]:
        return {
            **asdict(self),
            "amount_due_cents": self.amount_due_cents,
            "outstanding_cents": self.outstanding_cents,
            "status": self.status(as_of),
        }


_INSTALMENT_SELECT = (
    "SELECT i.*, p.grace_days AS plan_grace_days,"
    " COALESCE(SUM(CASE WHEN pay.voided_at IS NULL THEN a.amount_cents END), 0)"
    " AS paid_cents FROM payment_plan_instalments i"
    " JOIN payment_plans p ON p.id = i.plan_id"
    " LEFT JOIN payment_plan_allocations a ON a.instalment_id = i.id"
    " LEFT JOIN payments pay ON pay.id = a.payment_id"
)


def _instalment_from_row(row: sqlite3.Row) -> Instalment:
    return Instalment(
        id=int(row["id"]),
        plan_id=int(row["plan_id"]),
        seq=int(row["seq"]),
        kind=str(row["kind"]),
        due_on=str(row["due_on"]),
        amount_cents=int(row["amount_cents"]),
        late_fee_cents=int(row["late_fee_cents"]),
        late_fee_waived=row["late_fee_waived_at"] is not None,
        paid_cents=int(row["paid_cents"]),
        grace_days=int(row["plan_grace_days"]),
        cancelled_at=row["cancelled_at"],
    )


def plan_instalments(store: Store, plan_id: int) -> list[Instalment]:
    rows = store.all(
        _INSTALMENT_SELECT + " WHERE i.plan_id = ? GROUP BY i.id ORDER BY i.due_on, i.seq, i.id",
        (plan_id,),
    )
    return [_instalment_from_row(row) for row in rows]


def get_instalment(store: Store, instalment_id: int) -> Instalment:
    get_or_404(store, "payment plan instalment", instalment_id)
    row = store.one(_INSTALMENT_SELECT + " WHERE i.id = ? GROUP BY i.id", (instalment_id,))
    assert row is not None
    return _instalment_from_row(row)


def plan_summary(store: Store, plan_id: int, *, as_of: date) -> dict[str, object]:
    plan = get_plan(store, plan_id)
    instalments = plan_instalments(store, plan_id)
    live = [i for i in instalments if i.cancelled_at is None]
    outstanding = [i for i in live if i.outstanding_cents > 0]
    return {
        **plan.to_dict(),
        "paid_cents": sum(i.paid_cents for i in live),
        "outstanding_cents": sum(i.outstanding_cents for i in live),
        "next_due_on": min((i.due_on for i in outstanding), default=None),
        "missed_count": sum(1 for i in live if i.status(as_of) == "overdue"),
        "instalments": [i.to_dict(as_of) for i in instalments],
    }
