"""Money handling: integer USD cents everywhere, exact parsing at the edge.

Amounts enter as decimal strings (``"12.50"``) and are converted with
:class:`~decimal.Decimal` so no binary float ever touches a price.
Fractional cents are refused loudly instead of being rounded, because a
silently rounded firing fee becomes a member dispute later.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from kilnkeeper.errors import ValidationError

_AMOUNT_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def parse_cents(raw: str, *, field: str = "amount") -> int:
    """Parse a decimal amount string into integer cents.

    Accepts ``"12"``, ``"12.5"`` and ``"12.50"``; refuses ``"12.505"``
    (fractional cents), thousands separators, currency symbols and blanks.
    """
    text = raw.strip()
    if not _AMOUNT_RE.match(text):
        raise ValidationError(f"{field} must be a plain decimal amount, got {raw!r}")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise ValidationError(f"{field} is not a valid amount: {raw!r}") from exc
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValidationError(f"{field} must not contain fractional cents: {raw!r}")
    return int(cents)


def require_non_negative(cents: int, *, field: str = "amount") -> int:
    if cents < 0:
        raise ValidationError(f"{field} must not be negative")
    return cents


def require_positive(cents: int, *, field: str = "amount") -> int:
    if cents <= 0:
        raise ValidationError(f"{field} must be greater than zero")
    return cents


def format_cents(cents: int) -> str:
    """Render integer cents as a plain decimal string, e.g. ``-3.05``."""
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def split_cents(total_cents: int, weights: list[int]) -> list[int]:
    """Split ``total_cents`` across ``weights`` with no cent lost or invented.

    Uses the largest-remainder method: each share starts at its floor, then
    leftover cents go one each to the shares with the largest fractional
    remainders, ties broken by position so results are deterministic.
    """
    if not weights:
        raise ValidationError("cannot split an amount across zero shares")
    if any(weight < 0 for weight in weights):
        raise ValidationError("split weights must not be negative")
    weight_sum = sum(weights)
    if weight_sum == 0:
        raise ValidationError("split weights must not all be zero")
    if total_cents < 0:
        return [-share for share in split_cents(-total_cents, weights)]

    shares: list[int] = []
    remainders: list[tuple[int, int]] = []
    for index, weight in enumerate(weights):
        numerator = total_cents * weight
        share, remainder = divmod(numerator, weight_sum)
        shares.append(share)
        remainders.append((remainder, index))
    leftover = total_cents - sum(shares)
    for _remainder, index in sorted(remainders, key=lambda item: (-item[0], item[1])):
        if leftover == 0:
            break
        shares[index] += 1
        leftover -= 1
    return shares


def apply_percent(cents: int, percent: int) -> int:
    """Return ``percent`` percent of ``cents``, rounded half-up to a cent."""
    if percent < 0:
        raise ValidationError("percent must not be negative")
    numerator = cents * percent
    if numerator >= 0:
        return (numerator + 50) // 100
    return -((-numerator + 50) // 100)
