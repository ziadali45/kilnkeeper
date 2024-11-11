from __future__ import annotations

import json
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_supplier_and_po_cli_end_to_end(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(cli_db, "material", "add", "--name", "Stoneware clay", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "supplier",
            "add",
            "--name",
            "Clay Works",
            "--lead-time-days",
            "7",
            "--actor",
            "desk",
        )
        == 0
    )
    supplier = _json(capsys)
    assert supplier["name"] == "Clay Works"
    assert (
        run_cli(
            cli_db,
            "supplier",
            "quote",
            "1",
            "--material",
            "1",
            "--price",
            "1.20",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "po", "create", "--supplier", "1", "--actor", "desk") == 0
    order = _json(capsys)
    assert order["status"] == "draft"
    assert (
        run_cli(
            cli_db,
            "--json",
            "po",
            "add-line",
            "1",
            "--material",
            "1",
            "--grams",
            "25000",
            "--actor",
            "desk",
        )
        == 0
    )
    line = _json(capsys)
    assert line["expected_cents"] == 3000
    assert run_cli(cli_db, "po", "place", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "po",
            "receive",
            "1",
            "--line",
            "1:10000:13.00",
            "--request-id",
            "delivery-1",
            "--actor",
            "desk",
        )
        == 0
    )
    receipt = _json(capsys)
    assert receipt["order_status"] == "partially_received"
    assert (
        run_cli(
            cli_db,
            "--json",
            "po",
            "receive",
            "1",
            "--line",
            "1:15000:18.00",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["order_status"] == "received"
    assert run_cli(cli_db, "--json", "po", "show", "1") == 0
    shown = _json(capsys)
    totals = cast("dict[str, object]", shown["totals"])
    assert totals["received_cents"] == 3100
    assert totals["variance_cents"] == 100
    assert run_cli(cli_db, "--json", "supplier", "prices", "--material", "1") == 0
    prices = json.loads(capsys.readouterr().out)
    assert {point["kind"] for point in prices} == {"quote", "expected", "actual"}


def test_po_cli_errors(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(cli_db, "supplier", "show", "99") == 1
    capsys.readouterr()
    assert run_cli(cli_db, "supplier", "add", "--name", "Clay Works", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "supplier", "add", "--name", "clay works", "--actor", "desk") == 1
    capsys.readouterr()
    assert run_cli(cli_db, "po", "create", "--supplier", "1", "--actor", "desk") == 0
    capsys.readouterr()
    # Placing an empty draft is a conflict (exit 1).
    assert run_cli(cli_db, "po", "place", "1", "--actor", "desk") == 1
    capsys.readouterr()
    # Malformed receipt line is unusable input (exit 2).
    assert run_cli(cli_db, "po", "receive", "1", "--line", "bogus", "--actor", "desk") == 2
    capsys.readouterr()
    for argv in (
        ("supplier", "list"),
        ("supplier", "quotes"),
        ("po", "list"),
        ("po", "receipts", "1"),
    ):
        assert run_cli(cli_db, "--json", *argv) == 0, argv
        capsys.readouterr()
    assert (
        run_cli(cli_db, "po", "cancel", "1", "--reason", "no longer needed", "--actor", "desk") == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "supplier", "deactivate", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "supplier", "reactivate", "1", "--actor", "desk") == 0
    capsys.readouterr()
