"""Tool library: catalogue, checkout, return, lost and found.

Deposit accounting is gross, never netted: the deposit is charged at
checkout, overdue and damage are charged gross at return, and the
deposit is refunded gross as an adjustment. The statement shows every
leg and the balance nets correctly with no netting arithmetic.
"""

from __future__ import annotations

from kilnkeeper.errors import ValidationError

MAX_CENTS = 100_000_000


def _cents(value: int, field: str, *, positive: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of cents")
    low = 1 if positive else 0
    if not low <= value <= MAX_CENTS:
        raise ValidationError(f"{field} must be between {low} and {MAX_CENTS} cents")
    return value


def _code(raw: str) -> str:
    code = raw.strip().upper()
    if not code or len(code) > 32 or any(c.isspace() for c in code):
        raise ValidationError("tool code must be 1-32 characters without spaces")
    return code
