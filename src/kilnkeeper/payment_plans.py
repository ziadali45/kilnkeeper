"""Payment plans: schedule money already owed, allocate real payments.

A plan never creates principal; the ledger stays the source of truth.
The only new money is a late fee, charged through billing as a sourced
idempotent charge. Payments made through the plan allocate oldest
first; ordinary ledger payments do not allocate (documented behaviour,
so the desk uses ``payment-plan pay`` for plan money).
"""

from __future__ import annotations

from datetime import date, timedelta

from kilnkeeper.errors import (
    ValidationError,
)
from kilnkeeper.payment_plan_model import (
    INTERVALS,
)
from kilnkeeper.timewin import parse_date


def _validate_terms(
    *,
    instalment_count: int,
    interval: str,
    first_due_on: str,
    grace_days: int,
    late_fee_percent: int,
    late_fee_cap_cents: int | None,
    default_after_missed: int,
    today: date,
) -> date:
    if isinstance(instalment_count, bool) or not 2 <= instalment_count <= 24:
        raise ValidationError("instalment count must be between 2 and 24")
    if interval not in INTERVALS:
        raise ValidationError(f"interval must be one of {INTERVALS}")
    first_due = date.fromisoformat(parse_date(first_due_on, field="first_due_on"))
    if not today <= first_due <= today + timedelta(days=366):
        raise ValidationError("first due date must be within the next year")
    if not 0 <= grace_days <= 30:
        raise ValidationError("grace days must be between 0 and 30")
    if not 0 <= late_fee_percent <= 25:
        raise ValidationError("late fee percent must be between 0 and 25")
    if late_fee_cap_cents is not None and late_fee_cap_cents <= 0:
        raise ValidationError("late fee cap must be positive")
    if late_fee_percent == 0 and late_fee_cap_cents is not None:
        raise ValidationError("a late fee cap needs a late fee percent")
    if not 1 <= default_after_missed <= 12:
        raise ValidationError("default threshold must be between 1 and 12")
    return first_due
