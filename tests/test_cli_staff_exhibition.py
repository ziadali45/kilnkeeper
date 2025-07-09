from __future__ import annotations

import json

import pytest

from kilnkeeper.cli import main


def run_cli(db: str, *argv: str) -> int:
    return main(["--db", db, "--json", *argv])


def _json(capsys: pytest.CaptureFixture[str]) -> object:
    return json.loads(capsys.readouterr().out)


def test_staff_cli_end_to_end(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run_cli(
            cli_db,
            "staff",
            "add",
            "--name",
            "Tess",
            "--role",
            "technician",
            "--hourly-rate",
            "20.00",
            "--actor",
            "manager",
        )
        == 0
    )
    staff = _json(capsys)
    assert staff["name"] == "Tess"  # type: ignore[index]
    assert run_cli(cli_db, "staff", "list", "--role", "technician") == 0
    assert len(_json(capsys)) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "staff", "show", "1") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "staff",
            "shift-schedule",
            "1",
            "--starts",
            "2027-05-01T09:00:00Z",
            "--ends",
            "2027-05-01T13:00:00Z",
            "--actor",
            "manager",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "staff", "shift-list", "--staff", "1") == 0
    assert len(_json(capsys)) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "staff", "shift-complete", "1", "--actor", "manager") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "staff", "timesheet", "1") == 0
    sheet = _json(capsys)
    assert sheet["unpaid_cents"] == 8000  # type: ignore[index]
    assert run_cli(cli_db, "staff", "pay-timesheet", "1", "--actor", "manager") == 0
    paid = _json(capsys)
    assert paid["total_cents"] == 8000  # type: ignore[index]
    assert run_cli(cli_db, "staff", "status", "1", "inactive", "--actor", "manager") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "report", "shift-coverage") == 0
    capsys.readouterr()
