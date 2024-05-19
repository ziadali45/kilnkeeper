import json

import pytest

from conftest import run_cli


@pytest.fixture()
def studio(cli_db_with_member: str) -> str:
    assert (
        run_cli(
            cli_db_with_member,
            "resource",
            "add",
            "--kind",
            "wheel",
            "--name",
            "Wheel 1",
            "--hourly-rate",
            "6.00",
            "--actor",
            "desk",
        )
        == 0
    )
    return cli_db_with_member


def _create(db: str, *extra: str) -> int:
    return run_cli(
        db,
        "series",
        "create",
        "--member",
        "1",
        "--resource",
        "1",
        "--start",
        "2027-03-22T10:00:00+01:00",
        "--end",
        "2027-03-22T12:00:00+01:00",
        "--timezone",
        "Europe/Berlin",
        *extra,
        "--actor",
        "desk",
    )


def test_series_cli_create_show_skip_cancel(
    studio: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _create(studio, "--count", "3") == 0
    capsys.readouterr()
    assert run_cli(studio, "--json", "series", "show", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["occurrence_count"] == 3
    assert len(payload["bookings"]) == 3
    assert run_cli(studio, "series", "skip", "1", "--date", "2027-03-29", "--actor", "desk") == 0
    assert run_cli(studio, "series", "cancel", "1", "--actor", "desk") == 0
    assert run_cli(studio, "series", "list", "--status", "cancelled") == 0


def test_series_cli_until_and_offset_mismatch(studio: str) -> None:
    assert _create(studio, "--until", "2027-04-05") == 0
    # Offset disagrees with Europe/Berlin on that date: unusable input.
    code = run_cli(
        studio,
        "series",
        "create",
        "--member",
        "1",
        "--resource",
        "1",
        "--start",
        "2027-05-03T10:00:00+01:00",
        "--end",
        "2027-05-03T12:00:00+01:00",
        "--timezone",
        "Europe/Berlin",
        "--count",
        "2",
        "--actor",
        "desk",
    )
    assert code == 2
