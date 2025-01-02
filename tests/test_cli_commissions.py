from __future__ import annotations

import json
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_commission_create_list_show(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
            "commission",
            "create",
            "--client",
            "1",
            "--title",
            "Dinner set",
            "--total",
            "250.00",
            "--quantity",
            "6",
            "--actor",
            "desk",
        )
        == 0
    )
    created = _json(capsys)
    assert created["status"] == "quoted"
    assert created["total_price_cents"] == 25_000
    assert created["deposit_due_cents"] == 12_500
    assert run_cli(cli_db, "--json", "commission", "show", "1") == 0
    assert _json(capsys)["title"] == "Dinner set"
    assert run_cli(cli_db, "commission", "list", "--status", "quoted") == 0
    assert "Dinner set" in capsys.readouterr().out
