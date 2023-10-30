import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


def run(db: str, *argv: str) -> int:
    return main(["--db", db, *argv])


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert run(path, "init") == 0
    assert (
        run(
            path,
            "member",
            "add",
            "--name",
            "Ada",
            "--email",
            "ada@example.org",
            "--actor",
            "desk",
        )
        == 0
    )
    return path


def test_charge_pay_balance_statement(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert (
        run(
            db,
            "--json",
            "billing",
            "charge",
            "--member",
            "1",
            "--amount",
            "12.50",
            "--description",
            "Glaze workshop",
            "--actor",
            "desk",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["amount_cents"] == 1250

    assert (
        run(
            db,
            "billing",
            "pay",
            "--member",
            "1",
            "--amount",
            "5.00",
            "--method",
            "card",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run(db, "--json", "billing", "balance", "1") == 0
    balance = json.loads(capsys.readouterr().out)
    assert balance == {"member_id": 1, "balance_cents": 750, "balance": "7.50"}

    assert run(db, "--json", "billing", "statement", "1") == 0
    entries = json.loads(capsys.readouterr().out)
    assert [entry["running_balance_cents"] for entry in entries] == [1250, 750]


def test_adjust_and_void_via_cli(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db,
            "billing",
            "charge",
            "--member",
            "1",
            "--amount",
            "10.00",
            "--description",
            "Clay bag",
            "--actor",
            "desk",
        )
        == 0
    )
    assert (
        run(
            db,
            "billing",
            "adjust",
            "--member",
            "1",
            "--amount",
            "-2.50",
            "--description",
            "Goodwill credit",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run(db, "--json", "billing", "balance", "1") == 0
    assert json.loads(capsys.readouterr().out)["balance_cents"] == 750

    assert (
        run(db, "billing", "void-charge", "1", "--reason", "wrong member", "--actor", "desk") == 0
    )
    capsys.readouterr()
    assert run(db, "--json", "billing", "charges", "1") == 0
    assert [c["kind"] for c in json.loads(capsys.readouterr().out)] == ["adjustment"]
    assert run(db, "--json", "billing", "charges", "1", "--include-voided") == 0
    assert len(json.loads(capsys.readouterr().out)) == 2


def test_billing_bad_amount_exit_2(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert (
        run(
            db,
            "--json",
            "billing",
            "charge",
            "--member",
            "1",
            "--amount",
            "1.005",
            "--description",
            "Fractional cents",
            "--actor",
            "desk",
        )
        == 2
    )
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "validation_error"
