import json

import pytest

from conftest import add_member_cli, run_cli

START = "2027-03-02T10:00:00Z"
END = "2027-03-02T12:00:00Z"


@pytest.fixture()
def booked_wheel(cli_db_with_member: str) -> str:
    db = cli_db_with_member
    assert add_member_cli(db, name="Grace", email="grace@example.org") == 0
    assert (
        run_cli(
            db,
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
    assert (
        run_cli(
            db,
            "booking",
            "create",
            "--member",
            "1",
            "--resource",
            "1",
            "--start",
            START,
            "--end",
            END,
            "--actor",
            "desk",
        )
        == 0
    )
    return db


def join_argv(member: str = "2") -> tuple[str, ...]:
    return (
        "waitlist",
        "join",
        "--member",
        member,
        "--resource",
        "1",
        "--start",
        START,
        "--end",
        END,
        "--actor",
        "desk",
    )


def test_waitlist_join_list_claim_flow(
    booked_wheel: str, capsys: pytest.CaptureFixture[str]
) -> None:
    db = booked_wheel
    capsys.readouterr()
    assert run_cli(db, "--json", *join_argv()) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["status"] == "waiting"
    assert entry["position"] == 1

    assert run_cli(db, "booking", "cancel", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(db, "--json", "waitlist", "show", str(entry["id"])) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "offered"

    assert run_cli(db, "--json", "waitlist", "claim", str(entry["id"]), "--actor", "desk") == 0
    booking = json.loads(capsys.readouterr().out)
    assert booking["member_id"] == 2
    assert booking["price_cents"] == 1200


def test_waitlist_join_available_is_exit_1(
    booked_wheel: str, capsys: pytest.CaptureFixture[str]
) -> None:
    db = booked_wheel
    assert run_cli(db, "booking", "cancel", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(db, *join_argv()) == 1
    assert "book directly" in capsys.readouterr().err


def test_waitlist_sweep_and_promote_empty(booked_wheel: str) -> None:
    db = booked_wheel
    assert run_cli(db, "waitlist", "sweep", "--actor", "desk") == 0
    assert run_cli(db, "waitlist", "promote", "--resource", "1", "--actor", "desk") == 0
    assert run_cli(db, "waitlist", "list", "--status", "offered") == 0
