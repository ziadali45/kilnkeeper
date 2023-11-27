"""Membership CLI through main(): text, JSON and exit codes."""

from __future__ import annotations

import json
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
    return path


def test_plan_and_membership_flow(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "--db",
                db,
                "--json",
                "plan",
                "add",
                "--name",
                "Monthly Maker",
                "--price",
                "90.00",
                "--period-days",
                "30",
                "--wheel-minutes",
                "600",
                "--firing-units",
                "10",
                "--max-freeze-days",
                "14",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    plan = json.loads(capsys.readouterr().out)
    assert plan["price_cents"] == 9000

    assert (
        main(
            [
                "--db",
                db,
                "--json",
                "membership",
                "sell",
                "--member",
                "1",
                "--plan",
                str(plan["id"]),
                "--starts-at",
                "2027-03-01T09:00:00Z",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    period = json.loads(capsys.readouterr().out)
    assert period["window"] == {"start": "2027-03-01T09:00:00Z", "end": "2027-03-31T09:00:00Z"}

    assert (
        main(
            [
                "--db",
                db,
                "--json",
                "membership",
                "show",
                "--member",
                "1",
                "--at",
                "2027-03-10T09:00:00Z",
            ]
        )
        == 0
    )
    status = json.loads(capsys.readouterr().out)
    assert status["remaining"] == {"wheel_minutes": 600, "firing_units": 10}
    assert status["days_left"] == 21

    assert main(["--db", db, "membership", "allowance", str(period["id"])]) == 0
    assert "wheel_minutes=600" in capsys.readouterr().out

    assert (
        main(
            [
                "--db",
                db,
                "membership",
                "freeze",
                str(period["id"]),
                "--from",
                "2027-03-10T09:00:00Z",
                "--to",
                "2027-03-17T09:00:00Z",
                "--reason",
                "travel",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["--db", db, "--json", "membership", "list", "--member", "1"]) == 0
    periods = json.loads(capsys.readouterr().out)
    assert periods[0]["window"]["end"] == "2027-04-07T09:00:00Z"


def test_membership_cli_errors(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    # Unknown member: domain refusal, exit 1.
    assert (
        main(
            [
                "--db",
                db,
                "--json",
                "membership",
                "sell",
                "--member",
                "99",
                "--plan",
                "1",
                "--actor",
                "desk",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "not_found"
    # Fractional cents: unusable input, exit 2.
    assert (
        main(
            [
                "--db",
                db,
                "plan",
                "add",
                "--name",
                "Bad",
                "--price",
                "9.999",
                "--period-days",
                "30",
                "--actor",
                "desk",
            ]
        )
        == 2
    )
    capsys.readouterr()
    # Naive datetime: exit 2, never guessed.
    assert (
        main(
            [
                "--db",
                db,
                "membership",
                "sell",
                "--member",
                "1",
                "--plan",
                "1",
                "--starts-at",
                "2027-03-01T09:00:00",
                "--actor",
                "desk",
            ]
        )
        == 2
    )
