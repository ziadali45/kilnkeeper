"""Time windows: the scheduling primitive every booking rule builds on.

A window is a half-open interval ``[start, end)`` of timezone-aware
datetimes. Half-open matters in a studio: a wheel booked 10:00-12:00 and
another booked 12:00-14:00 do not conflict, and the member handing over at
noon is not double-booked for an instant.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from kilnkeeper.errors import ValidationError

__all__ = ["UTC", "TimeWindow", "parse_instant", "format_instant", "utcnow"]


def parse_instant(raw: str, *, field: str = "time") -> datetime:
    """Parse an ISO-8601 instant; naive values are refused, never guessed."""
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(f"{field} must be an ISO-8601 datetime, got {raw!r}") from exc
    if parsed.tzinfo is None:
        raise ValidationError(f"{field} must include a timezone offset, got {raw!r}")
    if parsed.microsecond:
        raise ValidationError(f"{field} must be whole seconds, got {raw!r}")
    return parsed.astimezone(UTC)


def parse_date(raw: str, *, field: str = "date") -> str:
    """Validate an ISO calendar date; return its canonical text."""
    try:
        return date.fromisoformat(raw.strip()).isoformat()
    except ValueError as exc:
        raise ValidationError(f"{field} must be an ISO date, got {raw!r}") from exc


def format_instant(value: datetime) -> str:
    """Render an aware datetime as a UTC ISO-8601 string with ``Z``."""
    if value.tzinfo is None:
        raise ValidationError("cannot format a naive datetime")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, order=True)
class Window:
    """A half-open ``[start, end)`` interval; ``end`` must follow ``start``."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValidationError("window bounds must be timezone-aware")
        if self.end <= self.start:
            raise ValidationError("window end must be after its start")

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    @property
    def minutes(self) -> int:
        return int(self.duration.total_seconds()) // 60

    def overlaps(self, other: Window) -> bool:
        return self.start < other.end and other.start < self.end

    def touches(self, other: Window) -> bool:
        """True when one window starts exactly where the other ends."""
        return self.end == other.start or other.end == self.start

    def contains(self, instant: datetime) -> bool:
        return self.start <= instant < self.end

    def contains_window(self, other: Window) -> bool:
        return self.start <= other.start and other.end <= self.end

    def intersection(self, other: Window) -> Window | None:
        start = max(self.start, other.start)
        end = min(self.end, other.end)
        if end <= start:
            return None
        return Window(start, end)

    def with_buffer(self, *, before: timedelta, after: timedelta) -> Window:
        """Expand by setup/cleanup buffers; negative buffers are refused."""
        if before < timedelta(0) or after < timedelta(0):
            raise ValidationError("buffers must not be negative")
        return Window(self.start - before, self.end + after)

    def to_dict(self) -> dict[str, str]:
        return {"start": format_instant(self.start), "end": format_instant(self.end)}


def parse_window(start_raw: str, end_raw: str) -> Window:
    return Window(parse_instant(start_raw, field="start"), parse_instant(end_raw, field="end"))


def merge_windows(windows: list[Window]) -> list[Window]:
    """Merge overlapping or touching windows into a sorted disjoint list."""
    merged: list[Window] = []
    for window in sorted(windows):
        if merged and (merged[-1].overlaps(window) or merged[-1].touches(window)):
            last = merged[-1]
            merged[-1] = Window(last.start, max(last.end, window.end))
        else:
            merged.append(window)
    return merged


def free_gaps(busy: list[Window], within: Window, *, minimum: timedelta) -> list[Window]:
    """Gaps of at least ``minimum`` inside ``within`` not covered by ``busy``."""
    gaps: list[Window] = []
    cursor = within.start
    for block in merge_windows([w for w in busy if w.overlaps(within)]):
        clipped = block.intersection(within)
        if clipped is None:  # pragma: no cover - overlaps() already filtered
            continue
        if clipped.start - cursor >= minimum and clipped.start > cursor:
            gaps.append(Window(cursor, clipped.start))
        cursor = max(cursor, clipped.end)
    if within.end - cursor >= minimum and within.end > cursor:
        gaps.append(Window(cursor, within.end))
    return gaps
