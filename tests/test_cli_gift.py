from __future__ import annotations

import json
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_gift_cli_flow(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run_cli(
            cli_db,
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
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "gift",
            "issue",
            "--amount",
            "50.00",
            "--method",
            "card",
            "--actor",
            "desk",
        )
        == 0
    )
    issued = _json(capsys)
    code = str(issued["code"])
    assert issued["balance_cents"] == 5000
    assert run_cli(cli_db, "--json", "gift", "balance", code) == 0
    assert _json(capsys)["balance_cents"] == 5000
    assert (
        run_cli(
            cli_db,
            "--json",
            "gift",
            "redeem",
            code,
            "--member",
            "1",
            "--amount",
            "20.00",
            "--actor",
            "desk",
        )
        == 0
    )
    redeemed = _json(capsys)
    assert redeemed["balance_cents"] == 3000
    assert run_cli(cli_db, "--json", "gift", "liability") == 0
    assert _json(capsys)["outstanding_liability_cents"] == 3000
    assert run_cli(cli_db, "--json", "gift", "list") == 0
    assert "3000" in capsys.readouterr().out
    assert run_cli(cli_db, "gift", "balance", "XXXX-XXXX-XXXX-XXXX") == 1
    capsys.readouterr()


def test_gift_cli_lifecycle(cli_db_with_member: str, capsys: pytest.CaptureFixture[str]) -> None:
    db = cli_db_with_member
    assert run_cli(db, "--json", "gift", "issue", "--amount", "40.00", "--actor", "desk") == 0
    issued = _json(capsys)
    card_id = str(issued["id"])
    assert run_cli(db, "--json", "gift", "show", card_id) == 0
    assert _json(capsys)["balance_cents"] == 4000
    assert run_cli(db, "--json", "gift", "events", card_id) == 0
    assert "issue" in capsys.readouterr().out
    assert run_cli(db, "--json", "gift", "freeze", card_id, "--actor", "desk") == 0
    assert _json(capsys)["effective_status"] == "frozen"
    assert run_cli(db, "--json", "gift", "unfreeze", card_id, "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(db, "--json", "gift", "reload", card_id, "--amount", "10.00", "--actor", "desk")
        == 0
    )
    assert _json(capsys)["balance_cents"] == 5000
    assert (
        run_cli(db, "--json", "gift", "replace", card_id, "--reason", "lost", "--actor", "desk")
        == 0
    )
    replaced = _json(capsys)
    assert replaced["balance_cents"] == 5000 and replaced["code"]
    new_id = str(replaced["id"])
    assert (
        run_cli(db, "--json", "gift", "void", new_id, "--reason", "fraud", "--actor", "desk") == 0
    )
    assert _json(capsys)["balance_cents"] == 0
    assert run_cli(db, "--json", "gift", "expire-sweep", "--actor", "desk") == 0
    assert json.loads(capsys.readouterr().out) == []


def test_gift_adjust_cli(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(cli_db, "--json", "gift", "issue", "--amount", "50.00", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "gift",
            "adjust",
            "1",
            "--amount=-5.00",
            "--note",
            "desk over-issued",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["balance_cents"] == 4500
