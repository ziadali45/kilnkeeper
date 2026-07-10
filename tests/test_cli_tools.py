"""Tool CLI: round trip through checkout and return."""

from __future__ import annotations

import json

import pytest

from kilnkeeper.cli import main


def _json(db: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    assert main(["--db", db, "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_tool_cli_round_trip(cli_db_with_member: str, capsys: pytest.CaptureFixture[str]) -> None:
    db = cli_db_with_member
    tool = _json(
        db,
        capsys,
        "tool",
        "add",
        "--code",
        "band-01",
        "--name",
        "Banding wheel",
        "--category",
        "wheel_accessory",
        "--replacement-value",
        "120.00",
        "--deposit",
        "30.00",
        "--daily-overdue-fee",
        "2.50",
        "--actor",
        "desk",
    )
    assert isinstance(tool, dict) and tool["code"] == "BAND-01"
    loan = _json(db, capsys, "tool", "checkout", "1", "--member", "1", "--actor", "desk")
    assert isinstance(loan, dict) and loan["status"] == "open"
    listed = _json(db, capsys, "tool", "loan-list", "--status", "open")
    assert isinstance(listed, list) and len(listed) == 1
    returned = _json(db, capsys, "tool", "return", "1", "--condition", "good", "--actor", "desk")
    assert isinstance(returned, dict) and returned["status"] == "returned"
    report = _json(db, capsys, "report", "tools")
    assert isinstance(report, dict) and report["open_loans"] == 0
    storage = _json(db, capsys, "report", "storage")
    assert isinstance(storage, dict) and storage["active_assignments"] == 0
