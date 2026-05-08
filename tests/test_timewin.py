from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.errors import ValidationError
from kilnkeeper.timewin import (
    Window,
    format_instant,
    free_gaps,
    merge_windows,
    parse_date,
    parse_instant,
    parse_window,
)

UTC = timezone.utc


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, 2, hour, minute, tzinfo=UTC)


def test_parse_instant_requires_timezone() -> None:
    assert parse_instant("2026-03-02T10:00:00Z") == at(10)
    assert parse_instant("2026-03-02T12:00:00+02:00") == at(10)
    with pytest.raises(ValidationError):
        parse_instant("2026-03-02T10:00:00")
    with pytest.raises(ValidationError):
        parse_instant("next tuesday")


def test_format_instant_round_trip() -> None:
    assert format_instant(at(10, 30)) == "2026-03-02T10:30:00Z"
    assert parse_instant(format_instant(at(23, 59))) == at(23, 59)


def test_window_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Window(at(12), at(12))
    with pytest.raises(ValidationError):
        Window(at(12), at(10))


def test_half_open_overlap_semantics() -> None:
    morning = Window(at(10), at(12))
    noon = Window(at(12), at(14))
    assert not morning.overlaps(noon)
    assert morning.touches(noon)
    assert morning.overlaps(Window(at(11), at(13)))
    assert morning.contains(at(10))
    assert not morning.contains(at(12))


def test_intersection_and_buffer() -> None:
    window = Window(at(10), at(12))
    assert window.intersection(Window(at(11), at(13))) == Window(at(11), at(12))
    assert window.intersection(Window(at(12), at(13))) is None
    buffered = window.with_buffer(before=timedelta(minutes=15), after=timedelta(minutes=30))
    assert buffered == Window(at(9, 45), at(12, 30))
    with pytest.raises(ValidationError):
        window.with_buffer(before=timedelta(minutes=-1), after=timedelta(0))


def test_merge_and_free_gaps() -> None:
    busy = [Window(at(10), at(11)), Window(at(11), at(12)), Window(at(14), at(15))]
    assert merge_windows(busy) == [Window(at(10), at(12)), Window(at(14), at(15))]
    gaps = free_gaps(busy, Window(at(9), at(17)), minimum=timedelta(hours=1))
    assert gaps == [Window(at(9), at(10)), Window(at(12), at(14)), Window(at(15), at(17))]
    assert free_gaps(busy, Window(at(9), at(17)), minimum=timedelta(hours=3)) == []


def test_parse_window() -> None:
    window = parse_window("2026-03-02T10:00:00Z", "2026-03-02T12:00:00Z")
    assert window.minutes == 120
    assert window.to_dict() == {
        "start": "2026-03-02T10:00:00Z",
        "end": "2026-03-02T12:00:00Z",
    }


def test_parse_date_validates_iso_dates() -> None:
    assert parse_date(" 2026-03-02 ") == "2026-03-02"
    with pytest.raises(ValidationError):
        parse_date("banana", field="due_on")
    with pytest.raises(ValidationError):
        parse_date("2026-02-30")


def test_parse_instant_rejects_fractional_seconds() -> None:
    with pytest.raises(ValidationError, match="whole seconds"):
        parse_instant("2026-03-02T10:00:00.900Z")
