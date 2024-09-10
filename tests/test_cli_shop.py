from __future__ import annotations

import json

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> object:
    return json.loads(capsys.readouterr().out)


def test_shop_cli_end_to_end(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
            "product",
            "add",
            "--sku",
            "TOOL-1",
            "--name",
            "Rib tool",
            "--price",
            "8.50",
            "--actor",
            "desk",
        )
        == 0
    )
    product = _json(capsys)
    assert isinstance(product, dict) and product["stock_units"] == 0
    assert run_cli(cli_db, "product", "receive", "1", "--quantity", "10", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "piece",
            "create",
            "--member",
            "1",
            "--title",
            "Vase",
            "--clay-body",
            "stoneware",
            "--weight-grams",
            "800",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    for state in (
        "drying",
        "trimmed",
        "bisque_queued",
        "bisque_fired",
        "glazing",
        "glaze_queued",
        "glaze_fired",
        "ready",
    ):
        assert run_cli(cli_db, "piece", "transition", "1", state, "--actor", "desk") == 0
        capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "listing",
            "add",
            "--piece",
            "1",
            "--price",
            "45.00",
            "--commission-percent",
            "30",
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
            "shop",
            "sell",
            "--product",
            "1:2",
            "--listing",
            "1",
            "--pay",
            "card",
            "--actor",
            "desk",
        )
        == 0
    )
    sale = _json(capsys)
    assert isinstance(sale, dict)
    assert sale["receipt_number"] == 1
    assert sale["total_cents"] == 6200
    assert run_cli(cli_db, "--json", "shop", "sale", "--receipt", "1") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "shop", "payouts", "--status", "owed") == 0
    payouts = _json(capsys)
    assert isinstance(payouts, list) and payouts[0]["owed_cents"] == 3150
    assert (
        run_cli(cli_db, "shop", "payout-pay", "1", "--method", "transfer", "--actor", "desk") == 0
    )
    capsys.readouterr()
    item_id = sale["items"][0]["id"]
    assert (
        run_cli(
            cli_db,
            "--json",
            "shop",
            "return",
            "1",
            "--item",
            str(item_id),
            "--quantity",
            "1",
            "--refund-method",
            "card",
            "--actor",
            "desk",
        )
        == 0
    )
    returned = _json(capsys)
    assert isinstance(returned, dict) and returned["refund_cents"] == 850
    assert run_cli(cli_db, "--json", "product", "show", "1") == 0
    shown = _json(capsys)
    assert isinstance(shown, dict) and shown["stock_units"] == 9
    # Bad product line format exits 2; overselling exits 1.
    assert (
        run_cli(cli_db, "shop", "sell", "--product", "1x2", "--pay", "cash", "--actor", "desk") == 2
    )
    capsys.readouterr()
    assert (
        run_cli(cli_db, "shop", "sell", "--product", "1:99", "--pay", "cash", "--actor", "desk")
        == 1
    )
    capsys.readouterr()


def test_shop_cli_listing_and_void(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    test_shop_cli_end_to_end(cli_db, capsys)
    for argv in (
        ("product", "list"),
        ("listing", "list"),
        ("listing", "show", "1"),
        ("shop", "sales"),
        ("shop", "payouts"),
    ):
        assert run_cli(cli_db, "--json", *argv) == 0, argv
        capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "product",
            "adjust",
            "1",
            "--quantity",
            "-1",
            "--reason",
            "damaged",
            "--waste",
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
            "shop",
            "sell",
            "--product",
            "1:1",
            "--pay",
            "cash",
            "--actor",
            "desk",
        )
        == 0
    )
    sale = _json(capsys)
    assert isinstance(sale, dict)
    assert (
        run_cli(cli_db, "shop", "void", str(sale["id"]), "--reason", "mistake", "--actor", "desk")
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "product", "retire", "1", "--actor", "desk") == 0
    capsys.readouterr()
