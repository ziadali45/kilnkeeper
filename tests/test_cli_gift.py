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
