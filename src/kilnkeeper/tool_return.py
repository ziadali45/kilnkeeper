"""Tool return, lost write-off and found refund."""

from __future__ import annotations

import math
from datetime import datetime

from kilnkeeper.timewin import parse_instant
from kilnkeeper.tool_model import ToolLoan


def overdue_days(due_at: datetime, moment: datetime) -> int:
    """Started 24-hour periods past due; exactly at due is zero."""
    if moment <= due_at:
        return 0
    return math.ceil((moment - due_at).total_seconds() / 86400)


def overdue_fee_cents(loan: ToolLoan, moment: datetime) -> tuple[int, int]:
    days = overdue_days(parse_instant(loan.due_at), moment)
    fee = min(days * loan.daily_overdue_fee_cents, loan.replacement_value_cents)
    return days, fee
