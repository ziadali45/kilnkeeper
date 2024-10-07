from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> object:
    return json.loads(capsys.readouterr().out)


def test_class_cli_end_to_end(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run_cli(
            cli_db,
            "member",
            "add",
            "--name",
            "Bob",
            "--email",
            "bob@example.org",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(cli_db, "resource", "add", "--kind", "room", "--name", "Room", "--actor", "desk")
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db, "resource", "add", "--kind", "wheel", "--name", "Wheel 1", "--actor", "desk"
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "instructor",
            "add",
            "--name",
            "Ada",
            "--email",
            "ada@example.org",
            "--hourly-pay",
            "45.00",
            "--actor",
            "desk",
        )
        == 0
    )
    instructor = _json(capsys)
    assert isinstance(instructor, dict) and instructor["hourly_pay_cents"] == 4500
    assert (
        run_cli(
            cli_db,
            "--json",
            "course",
            "add",
            "--title",
            "Intro",
            "--sessions",
            "2",
            "--session-minutes",
            "120",
            "--capacity",
            "2",
            "--fee",
            "120.00",
            "--actor",
            "desk",
        )
        == 0
    )
    course = _json(capsys)
    assert isinstance(course, dict) and course["fee_cents"] == 12000
    first = datetime.now(UTC) + timedelta(days=30)
    first = first.replace(hour=18, minute=0, second=0, microsecond=0)
    sessions = []
    for week in (0, 1):
        start = first + timedelta(weeks=week)
        sessions.append(
            f"{start.strftime('%Y-%m-%dT%H:%M:%SZ')}/"
            f"{(start + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )
    argv = [
        cli_db,
        "--json",
        "class",
        "schedule",
        "--course",
        "1",
        "--instructor",
        "1",
        "--room",
        "1",
        "--wheels",
        "1",
        "--actor",
        "desk",
    ]
    for session in sessions:
        argv += ["--session", session]
    assert run_cli(*argv) == 0
    offering = _json(capsys)
    assert isinstance(offering, dict)
    assert len(offering["sessions"]) == 2
    assert (
        run_cli(
            cli_db,
            "--json",
            "class",
            "enrol",
            "--offering",
            "1",
            "--member",
            "1",
            "--actor",
            "desk",
        )
        == 0
    )
    enrolment = _json(capsys)
    assert isinstance(enrolment, dict) and enrolment["fee_charged_cents"] == 12000
    assert run_cli(cli_db, "--json", "class", "roster", "1") == 0
    board = _json(capsys)
    assert isinstance(board, dict) and board["enrolled"] == 1
    assert (
        run_cli(
            cli_db,
            "class",
            "attendance",
            "--session",
            "1",
            "--enrolment",
            "1",
            "--mark",
            "present",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    # A future session cannot be completed (or paid) early.
    assert run_cli(cli_db, "class", "session-complete", "1", "--actor", "desk") == 1
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "instructor", "pay", "--session", "1", "--actor", "desk") == 1
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "instructor", "statement", "1") == 0
    statement = _json(capsys)
    assert isinstance(statement, dict) and statement["paid_cents"] == 0
    # Conflicts exit 1, bad input exits 2.
    assert (
        run_cli(cli_db, "class", "enrol", "--offering", "1", "--member", "1", "--actor", "desk")
        == 1
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "class",
            "schedule",
            "--course",
            "1",
            "--instructor",
            "1",
            "--room",
            "1",
            "--session",
            "not-a-window",
            "--actor",
            "desk",
        )
        == 2
    )
    capsys.readouterr()


def test_class_cli_listing_and_session_ops(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    test_class_cli_end_to_end(cli_db, capsys)
    for argv in (
        ("instructor", "list"),
        ("instructor", "show", "1"),
        ("course", "list"),
        ("course", "show", "1"),
        ("class", "list"),
        ("class", "show", "1"),
        ("class", "enrolments", "--offering", "1"),
        ("class", "session-list", "1"),
    ):
        assert run_cli(cli_db, "--json", *argv) == 0, argv
        capsys.readouterr()
    assert run_cli(cli_db, "course", "update", "1", "--fee", "130.00", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "instructor", "status", "1", "inactive", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "instructor", "status", "1", "active", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "class",
            "session-cancel",
            "2",
            "--reason",
            "snow",
            "--refund",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "class",
            "session-cancel",
            "1",
            "--reason",
            "snow",
            "--refund",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    # Cancelling every session completed the offering and enrolment,
    # so withdrawing afterwards is a conflict, not a silent success.
    assert run_cli(cli_db, "class", "withdraw", "1", "--actor", "desk") == 1
    capsys.readouterr()
    assert run_cli(cli_db, "course", "retire", "1", "--actor", "desk") == 0
    capsys.readouterr()
