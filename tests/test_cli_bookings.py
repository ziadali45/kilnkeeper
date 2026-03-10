import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kilnkeeper.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert main(["--db", path, "init"]) == 0
    assert (
        main(
            [
                "--db",
                path,
                "member",
                "add",
                "--name",
                "Ada",
                "--email",
                "ada@example.org",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "--db",
                path,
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
            ]
        )
        == 0
    )
    return path


def window(hours_from_now: int, length_hours: int = 2) -> tuple[str, str]:
    start = datetime.now(timezone.utc) + timedelta(hours=hours_from_now)
    end = start + timedelta(hours=length_hours)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return start.strftime(fmt), end.strftime(fmt)


def create(db: str, start: str, end: str) -> int:
    return main(
        [
            "--db",
            db,
            "--json",
            "booking",
            "create",
            "--member",
            "1",
            "--resource",
            "1",
            "--start",
            start,
            "--end",
            end,
            "--actor",
            "desk",
        ]
    )


def test_booking_create_list_show_complete(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    start, end = window(48)
    capsys.readouterr()
    assert create(db, start, end) == 0
    booking = json.loads(capsys.readouterr().out)
    assert booking["price_cents"] == 1200
    assert booking["status"] == "confirmed"

    assert main(["--db", db, "booking", "list", "--member", "1"]) == 0
    assert "status=confirmed" in capsys.readouterr().out

    assert main(["--db", db, "--json", "booking", "show", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == 1

    # A future booking cannot be completed before it starts.
    assert main(["--db", db, "booking", "complete", "1", "--actor", "desk"]) == 1
    assert "has not started" in capsys.readouterr().err


def test_booking_conflict_exit_1_and_bad_time_exit_2(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    start, end = window(48)
    assert create(db, start, end) == 0
    capsys.readouterr()
    assert create(db, start, end) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "conflict"

    assert create(db, "tomorrow-ish", end) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "validation_error"


def test_booking_cancel_early_is_free(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    start, end = window(72)
    assert create(db, start, end) == 0
    capsys.readouterr()
    assert main(["--db", db, "--json", "booking", "cancel", "1", "--actor", "desk"]) == 0
    cancelled = json.loads(capsys.readouterr().out)
    assert cancelled["status"] == "cancelled"
    assert cancelled["cancellation_fee_cents"] == 0
