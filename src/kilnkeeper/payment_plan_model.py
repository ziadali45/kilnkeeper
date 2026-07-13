"""Payment plan records, schedule arithmetic and derived state."""

from __future__ import annotations

import calendar
from datetime import date, timedelta

from kilnkeeper.errors import ValidationError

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
