"""Shared report period parsing and percentage arithmetic."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from kilnkeeper.errors import ValidationError
from kilnkeeper.timewin import UTC, format_instant, now_utc, parse_instant

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_DAYS = 30


@dataclass(frozen=True)
class Period:
    """Half-open ``[start, end)`` report period."""

    start: datetime
    end: datetime

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds()) // 60

    def to_dict(self) -> dict[str, str]:
        return {"from": format_instant(self.start), "to": format_instant(self.end)}


def parse_period_bound(raw: str, *, field: str) -> datetime:
    """A plain date means midnight UTC; instants need an offset."""
    text = raw.strip()
    if _DATE_RE.match(text):
        try:
            day = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValidationError(f"{field} is not a real date: {raw!r}") from exc
        return datetime.combine(day, time.min, tzinfo=UTC)
    return parse_instant(text, field=field)


def resolve_period(
    from_raw: str | None = None,
    to_raw: str | None = None,
    *,
    now: datetime | None = None,
) -> Period:
    """Default: the last 30 days ending now. ``from >= to`` refuses."""
    moment = now or now_utc()
    end = parse_period_bound(to_raw, field="to") if to_raw else moment
    start = (
        parse_period_bound(from_raw, field="from")
        if from_raw
        else end - timedelta(days=DEFAULT_DAYS)
    )
    if start >= end:
        raise ValidationError(
            "report period start must be before its end",
            details={"from": format_instant(start), "to": format_instant(end)},
        )
    return Period(start=start, end=end)


def percent(numerator: int, denominator: int) -> float | None:
    """One-decimal percentage via integer basis points.

    A zero denominator is ``None`` (no data), never ``0.0`` — the two
    answers mean different things to whoever reads the report.
    """
    if denominator == 0:
        return None
    basis_points = (numerator * 10_000) // denominator
    tenths = (basis_points + 5) // 10
    return tenths / 10


def report_envelope(name: str, period: Period, *, now: datetime | None = None) -> dict[str, object]:
    return {
        "report": name,
        "period": period.to_dict(),
        "generated_at": format_instant(now or now_utc()),
    }
