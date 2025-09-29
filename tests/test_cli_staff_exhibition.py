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
            "2026-05-01T09:00:00Z",
            "--ends",
            "2026-05-01T13:00:00Z",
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


def test_exhibition_cli_end_to_end(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    from kilnkeeper.members import create_member
    from kilnkeeper.pieces import create_piece
    from kilnkeeper.store import Store

    store = Store.open(cli_db)
    member = create_member(store, name="Ada", email="ada@example.org", actor="desk")
    piece = create_piece(
        store,
        member_id=member.id,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor="desk",
        initial_state="ready",
    )
    store.close()
    capsys.readouterr()
    assert (
        run_cli(cli_db, "resource", "add", "--kind", "room", "--name", "Gallery", "--actor", "desk")
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "exhibition",
            "create",
            "--name",
            "Spring",
            "--room",
            "1",
            "--starts",
            "2027-05-01T10:00:00Z",
            "--ends",
            "2027-05-04T10:00:00Z",
            "--entry-fee",
            "5.00",
            "--commission-percent",
            "20",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "exhibition", "list") == 0
    assert len(_json(capsys)) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "exhibition", "show", "1") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "exhibition",
            "entry-add",
            "1",
            "--piece",
            str(piece.id),
            "--asking-price",
            "100.00",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "exhibition", "entry-list", "1") == 0
    assert len(_json(capsys)) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "exhibition", "entry-accept", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "exhibition", "open", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "exhibition",
            "entry-judge",
            "1",
            "--judge",
            "Jo",
            "--award",
            "Best",
            "--rank",
            "1",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(cli_db, "exhibition", "entry-sell", "1", "--method", "card", "--actor", "desk") == 0
    )
    sale = _json(capsys)
    assert sale["owed_cents"] == 8000  # type: ignore[index]
    assert run_cli(cli_db, "exhibition", "sales", "--payout-status", "owed") == 0
    assert len(_json(capsys)) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "exhibition", "pay-maker", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "report", "exhibitions") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "exhibition", "close", "1", "--actor", "desk") == 0
    capsys.readouterr()


def test_rota_and_swap_cli(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "staff",
            "add",
            "--name",
            "Sam",
            "--role",
            "technician",
            "--hourly-rate",
            "15.00",
            "--actor",
            "manager",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "staff",
            "rota-add",
            "1",
            "--weekday",
            "1",
            "--starts",
            "09:00",
            "--ends",
            "13:00",
            "--actor",
            "manager",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "staff", "rota-list", "--staff", "1") == 0
    assert len(_json(capsys)) == 1  # type: ignore[arg-type]
    assert (
        run_cli(
            cli_db,
            "staff",
            "rota-run",
            "--week-start",
            "2027-05-03",
            "--weeks",
            "2",
            "--actor",
            "manager",
        )
        == 0
    )
    run = _json(capsys)
    assert run["created_count"] == 2  # type: ignore[index]
    assert run_cli(cli_db, "staff", "shift-swap", "1", "--to", "2", "--actor", "manager") == 0
    swapped = _json(capsys)
    assert swapped["staff_id"] == 2  # type: ignore[index]
    assert (
        run_cli(
            cli_db,
            "staff",
            "rota-add",
            "1",
            "--weekday",
            "9",
            "--starts",
            "09:00",
            "--ends",
            "13:00",
            "--actor",
            "manager",
        )
        != 0
    )
    capsys.readouterr()
