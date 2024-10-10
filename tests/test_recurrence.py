from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.errors import ValidationError
from kilnkeeper.recurrence import count_until, expand_series, validate_typed_anchor

UTC = timezone.utc
# Europe/Berlin springs forward 2027-03-28, falls back 2027-10-31.
BERLIN = "Europe/Berlin"


def test_wall_time_preserved_across_spring_forward() -> None:
    # Mondays 10:00 Berlin: 2027-03-22 is CET (UTC+1), 2027-03-29 CEST (UTC+2).
    first = datetime(2027, 3, 22, 9, 0, tzinfo=UTC)
    occurrences = expand_series(
        first, timezone_name=BERLIN, interval_weeks=1, count=3, duration_minutes=120
    )
    starts = [o.window.start for o in occurrences]
    assert starts == [
        datetime(2027, 3, 22, 9, 0, tzinfo=UTC),
        datetime(2027, 3, 29, 8, 0, tzinfo=UTC),
        datetime(2027, 4, 5, 8, 0, tzinfo=UTC),
    ]
    assert [o.local_date for o in occurrences] == ["2027-03-22", "2027-03-29", "2027-04-05"]
    assert all(o.window.minutes == 120 for o in occurrences)


def test_wall_time_preserved_across_fall_back() -> None:
    first = datetime(2027, 10, 25, 8, 0, tzinfo=UTC)  # 10:00 CEST
    occurrences = expand_series(
        first, timezone_name=BERLIN, interval_weeks=1, count=2, duration_minutes=60
    )
    assert occurrences[1].window.start == datetime(2027, 11, 1, 9, 0, tzinfo=UTC)


def test_nonexistent_local_time_refused() -> None:
    # Sundays 02:30 Berlin; 2027-03-28 02:30 does not exist.
    first = datetime(2027, 3, 21, 1, 30, tzinfo=UTC)
    with pytest.raises(ValidationError) as caught:
        expand_series(first, timezone_name=BERLIN, interval_weeks=1, count=2, duration_minutes=60)
    assert caught.value.details["date"] == "2027-03-28"


def test_unknown_timezone_and_bounds_refused() -> None:
    first = datetime(2027, 3, 22, 9, 0, tzinfo=UTC)
    with pytest.raises(ValidationError):
        expand_series(
            first, timezone_name="Mars/Olympus", interval_weeks=1, count=1, duration_minutes=60
        )
    with pytest.raises(ValidationError):
        expand_series(first, timezone_name=BERLIN, interval_weeks=5, count=1, duration_minutes=60)
    with pytest.raises(ValidationError):
        expand_series(first, timezone_name=BERLIN, interval_weeks=1, count=53, duration_minutes=60)


def test_interval_weeks_and_count_until() -> None:
    first = datetime(2027, 3, 22, 9, 0, tzinfo=UTC)
    occurrences = expand_series(
        first, timezone_name=BERLIN, interval_weeks=2, count=3, duration_minutes=90
    )
    assert [o.local_date for o in occurrences] == ["2027-03-22", "2027-04-05", "2027-04-19"]
    assert (
        count_until(
            first,
            timezone_name=BERLIN,
            interval_weeks=2,
            until_date="2027-04-19",
            duration_minutes=90,
        )
        == 3
    )
    with pytest.raises(ValidationError):
        count_until(
            first,
            timezone_name=BERLIN,
            interval_weeks=1,
            until_date="2027-03-21",
            duration_minutes=90,
        )


def test_ambiguous_fall_back_time_refused() -> None:
    # America/New_York falls back 2026-11-01; 01:30 occurs twice.
    # The fold=1 anchor (06:30Z) must not silently shift to 05:30Z.
    anchor = datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    with pytest.raises(ValidationError, match="ambiguous") as caught:
        expand_series(
            anchor,
            timezone_name="America/New_York",
            interval_weeks=1,
            count=2,
            duration_minutes=60,
        )
    assert caught.value.details["date"] == "2026-11-01"
    # A later occurrence landing in the repeated hour is refused too.
    first = datetime(2026, 10, 25, 5, 30, tzinfo=UTC)  # 01:30 EDT
    with pytest.raises(ValidationError, match="ambiguous"):
        expand_series(
            first,
            timezone_name="America/New_York",
            interval_weeks=1,
            count=2,
            duration_minutes=60,
        )
    # Typed fold=1 wall time gets the same clear refusal at the CLI edge.
    typed = datetime(2026, 11, 1, 1, 30, tzinfo=timezone(timedelta(hours=-5)))
    with pytest.raises(ValidationError, match="ambiguous"):
        validate_typed_anchor(typed, "America/New_York")


def test_count_until_interval_zero_is_typed_error() -> None:
    first = datetime(2027, 3, 22, 9, 0, tzinfo=UTC)
    for bad in (0, -1, 5):
        with pytest.raises(ValidationError):
            count_until(
                first,
                timezone_name=BERLIN,
                interval_weeks=bad,
                until_date="2027-04-19",
                duration_minutes=90,
            )
