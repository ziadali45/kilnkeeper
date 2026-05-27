"""Storage rentals: lockers, shelves and cubbies rented to members.

Fees and deposits snapshot onto the assignment at the moment it is
made, so repricing a unit never rewrites what a member already agreed
to. Money moves only through billing charges with source identities,
which makes every retried command idempotent.
"""

from __future__ import annotations

from kilnkeeper.errors import ValidationError

MAX_FEE_CENTS = 100_000_000


def _clean_code(raw: str) -> str:
    code = raw.strip().upper()
    if not code:
        raise ValidationError("storage units need a code")
    if len(code) > 32:
        raise ValidationError("storage unit code must be at most 32 characters")
    if any(character.isspace() for character in code):
        raise ValidationError("storage unit code must not contain spaces")
    return code


def _check_cents(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of cents")
    if not 0 <= value <= MAX_FEE_CENTS:
        raise ValidationError(f"{field} must be between 0 and {MAX_FEE_CENTS} cents")
    return value
