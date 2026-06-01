"""Storage assignment lifecycle: assign, renew, release, overdue."""

from __future__ import annotations

import calendar
from datetime import date

from kilnkeeper.errors import ValidationError


def add_months(start: date, months: int) -> date:
    """Calendar months later, clamping the day to the target month."""
    if months < 0:
        raise ValidationError("months must not be negative")
    index = start.year * 12 + (start.month - 1) + months
    year, month_zero = divmod(index, 12)
    month = month_zero + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def check_months(months: int) -> int:
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValidationError("months must be a whole number")
    if not 1 <= months <= 24:
        raise ValidationError("months must be between 1 and 24")
    return months
