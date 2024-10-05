"""Weekly series expansion in local wall-clock time.

A 10:00 class stays at 10:00 local across DST transitions; stored
occurrences are UTC windows of constant elapsed duration. The rule shape
is deliberately narrow — every N weeks, same local weekday and start,
fixed duration, bounded count — and arbitrary RRULE is out of scope.
A local time that does not exist on a spring-forward date, or occurs
twice on a fall-back date, is refused with the offending date named,
never silently shifted by an hour.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kilnkeeper.errors import ValidationError
from kilnkeeper.timewin import UTC, Window

MAX_OCCURRENCES = 52
MAX_INTERVAL_WEEKS = 4


@dataclass(frozen=True)
class Occurrence:
    """One expanded occurrence: its UTC window and local date."""

    window: Window
    local_date: str


def load_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError(f"unknown timezone: {name!r}") from exc


def _local_instant(zone: ZoneInfo, naive: datetime) -> datetime:
    """Attach ``zone`` to a naive wall time, refusing gap/ambiguous times.

    Round-tripping through UTC exposes spring-forward gaps: a wall time
    inside the gap comes back shifted. A fall-back wall time round-trips
    under both folds with different offsets; picking one silently would
    shift the anchor by an hour, so it is refused the same way.
    """
    aware = naive.replace(tzinfo=zone, fold=0)
    other = naive.replace(tzinfo=zone, fold=1)
    if aware.utcoffset() != other.utcoffset():
        both_real = all(
            candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == naive
            for candidate in (aware, other)
        )
        if both_real:
            raise ValidationError(
                f"local time {naive.isoformat()} is ambiguous in {zone.key} (DST fall-back)",
                details={"date": naive.date().isoformat(), "timezone": zone.key},
            )
    round_tripped = aware.astimezone(UTC).astimezone(zone)
    if round_tripped.replace(tzinfo=None) != naive:
        raise ValidationError(
            f"local time {naive.isoformat()} does not exist in {zone.key} (DST gap)",
            details={"date": naive.date().isoformat(), "timezone": zone.key},
        )
    return aware


def validate_typed_anchor(typed_start: datetime, timezone_name: str) -> None:
    """Refuse a typed wall time whose offset disagrees with the named zone.

    The domain anchors on an instant; this guards the CLI boundary where
    the user typed both a wall time and an offset: "10:00+01:00 in
    Europe/Berlin" in May is a mistake, not a 09:00 UTC booking.
    """
    if typed_start.tzinfo is None:
        raise ValidationError("first occurrence start must carry a timezone offset")
    zone = load_timezone(timezone_name)
    naive = typed_start.replace(tzinfo=None)
    if _local_instant(zone, naive).utcoffset() != typed_start.utcoffset():
        raise ValidationError(
            "first start offset does not agree with the named timezone on that date",
            details={"timezone": timezone_name, "date": naive.date().isoformat()},
        )


def expand_series(
    first_start: datetime,
    *,
    timezone_name: str,
    interval_weeks: int,
    count: int,
    duration_minutes: int,
) -> list[Occurrence]:
    """Expand a weekly series anchored at ``first_start`` (aware, UTC)."""
    if first_start.tzinfo is None:
        raise ValidationError("first occurrence start must be timezone-aware")
    if not 1 <= interval_weeks <= MAX_INTERVAL_WEEKS:
        raise ValidationError(f"interval_weeks must be between 1 and {MAX_INTERVAL_WEEKS}")
    if not 1 <= count <= MAX_OCCURRENCES:
        raise ValidationError(f"occurrence count must be between 1 and {MAX_OCCURRENCES}")
    if duration_minutes < 15:
        raise ValidationError("series duration must be at least 15 minutes")
    zone = load_timezone(timezone_name)
    first_local = first_start.astimezone(zone)
    naive_first = first_local.replace(tzinfo=None)
    occurrences: list[Occurrence] = []
    for index in range(count):
        naive = naive_first + timedelta(weeks=interval_weeks * index)
        start_utc = _local_instant(zone, naive).astimezone(UTC)
        window = Window(start_utc, start_utc + timedelta(minutes=duration_minutes))
        occurrences.append(Occurrence(window=window, local_date=naive.date().isoformat()))
    return occurrences


def count_until(
    first_start: datetime,
    *,
    timezone_name: str,
    interval_weeks: int,
    until_date: str,
    duration_minutes: int,
) -> int:
    """Occurrence count implied by an inclusive local ``until`` date."""
    if not 1 <= interval_weeks <= MAX_INTERVAL_WEEKS:
        raise ValidationError(f"interval_weeks must be between 1 and {MAX_INTERVAL_WEEKS}")
    zone = load_timezone(timezone_name)
    try:
        until = datetime.fromisoformat(until_date).date()
    except ValueError as exc:
        raise ValidationError(f"until must be a YYYY-MM-DD date, got {until_date!r}") from exc
    first_date = first_start.astimezone(zone).date()
    if until < first_date:
        raise ValidationError("until date is before the first occurrence")
    weeks = (until - first_date).days // (7 * interval_weeks)
    count = weeks + 1
    if count > MAX_OCCURRENCES:
        raise ValidationError(
            f"until date implies {count} occurrences, more than {MAX_OCCURRENCES}"
        )
    # Validate the expansion itself (DST gaps) before returning a count.
    expand_series(
        first_start,
        timezone_name=timezone_name,
        interval_weeks=interval_weeks,
        count=count,
        duration_minutes=duration_minutes,
    )
    return count
