import pytest

from kilnkeeper.errors import ValidationError
from kilnkeeper.money import (
    apply_percent,
    format_cents,
    parse_cents,
    require_non_negative,
    require_positive,
    split_cents,
)


@pytest.mark.parametrize(
    ("raw", "cents"),
    [("12", 1200), ("12.5", 1250), ("12.50", 1250), ("0.01", 1), ("-3.05", -305), (" 7 ", 700)],
)
def test_parse_cents_exact(raw: str, cents: int) -> None:
    assert parse_cents(raw) == cents


@pytest.mark.parametrize("raw", ["12.505", "1,000.00", "$5", "", "abc", "1.2.3", ".5", "5."])
def test_parse_cents_refuses(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_cents(raw)


def test_format_cents_round_trip() -> None:
    for cents in (0, 1, 99, 100, 1250, -305, 123456):
        assert parse_cents(format_cents(cents)) == cents
    assert format_cents(-305) == "-3.05"


def test_require_bounds() -> None:
    assert require_non_negative(0) == 0
    with pytest.raises(ValidationError):
        require_non_negative(-1)
    with pytest.raises(ValidationError):
        require_positive(0)


def test_split_cents_loses_nothing() -> None:
    assert split_cents(100, [1, 1, 1]) == [34, 33, 33]
    assert split_cents(101, [2, 1]) == [67, 34]
    assert split_cents(-100, [1, 1, 1]) == [-34, -33, -33]
    assert split_cents(500, [0, 1]) == [0, 500]
    for total in range(0, 250):
        assert sum(split_cents(total, [3, 5, 7, 11])) == total


def test_split_cents_refuses_bad_weights() -> None:
    with pytest.raises(ValidationError):
        split_cents(100, [])
    with pytest.raises(ValidationError):
        split_cents(100, [0, 0])
    with pytest.raises(ValidationError):
        split_cents(100, [1, -1])


def test_apply_percent_half_up() -> None:
    assert apply_percent(1000, 10) == 100
    assert apply_percent(105, 50) == 53
    assert apply_percent(-105, 50) == -53
    with pytest.raises(ValidationError):
        apply_percent(100, -1)
