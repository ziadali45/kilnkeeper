from __future__ import annotations

import json
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_promo_cli_add_check_pause(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run_cli(
            cli_db,
            "--json",
            "promo",
            "add",
            "--name",
            "Spring",
            "--code",
            "SPRING10",
            "--percent",
            "10",
            "--scope",
            "shop",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["code"] == "SPRING10"
    for _ in range(2):
        assert (
            run_cli(
                cli_db,
                "--json",
                "promo",
                "check",
                "--code",
                "spring10",
                "--subtotal",
                "100.00",
            )
            == 0
        )
        quote = _json(capsys)
        assert quote["discount_cents"] == 1000
        assert quote["total_cents"] == 9000
    assert run_cli(cli_db, "promo", "pause", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(cli_db, "--json", "promo", "check", "--code", "SPRING10", "--subtotal", "100.00")
        == 0
    )
    assert _json(capsys)["discount_cents"] == 0
    assert run_cli(cli_db, "--json", "promo", "list") == 0
    assert "SPRING10" in capsys.readouterr().out
