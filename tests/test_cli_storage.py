"""Storage CLI: text and JSON output, exit codes."""

from __future__ import annotations

import json

import pytest

from conftest import run_cli
from kilnkeeper.cli import main


def _json(db: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    assert main(["--db", db, "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_storage_cli_round_trip(
    cli_db_with_member: str, capsys: pytest.CaptureFixture[str]
) -> None:
    db = cli_db_with_member
    unit = _json(
        db,
        capsys,
        "storage",
        "unit-add",
        "--code",
        "l-01",
        "--kind",
        "locker",
        "--monthly-fee",
        "15.00",
        "--deposit",
        "50.00",
        "--actor",
        "desk",
    )
    assert isinstance(unit, dict) and unit["code"] == "L-01"
    assignment = _json(
        db,
        capsys,
        "storage",
        "assign",
        "1",
        "--member",
        "1",
        "--starts",
        "2027-01-15",
        "--months",
        "3",
        "--actor",
        "desk",
    )
    assert isinstance(assignment, dict) and assignment["ends_on"] == "2027-04-15"
    renewed = _json(db, capsys, "storage", "renew", "1", "--months", "1", "--actor", "desk")
    assert isinstance(renewed, dict) and renewed["ends_on"] == "2027-05-15"
    overdue = _json(db, capsys, "storage", "overdue", "--as-of", "2027-05-25")
    assert isinstance(overdue, list) and overdue[0]["days_overdue"] == 10
    assessed = _json(
        db, capsys, "storage", "assess-overdue", "1", "--through", "2027-05-25", "--actor", "desk"
    )
    assert isinstance(assessed, dict) and assessed["fee_cents"] == 500
    released = _json(db, capsys, "storage", "release", "1", "--on", "2027-05-25", "--actor", "desk")
    assert isinstance(released, dict) and released["status"] == "released"
    listed = _json(db, capsys, "storage", "assignments", "--status", "released")
    assert isinstance(listed, list) and len(listed) == 1


def test_storage_cli_errors(cli_db_with_member: str) -> None:
    db = cli_db_with_member
    assert run_cli(db, "storage", "unit-show", "99") == 1
    assert (
        run_cli(
            db,
            "storage",
            "unit-add",
            "--code",
            "L-01",
            "--kind",
            "locker",
            "--monthly-fee",
            "15.005",
            "--actor",
            "desk",
        )
        == 2
    )
    assert (
        run_cli(db, "storage", "assign", "1", "--member", "1", "--months", "0", "--actor", "desk")
        == 2
    )
