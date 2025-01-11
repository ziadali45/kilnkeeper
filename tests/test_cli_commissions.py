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


def test_commission_update_accept_start(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_cli(
        cli_db, "member", "add", "--name", "Ada", "--email", "ada@example.org", "--actor", "desk"
    )
    capsys.readouterr()
    run_cli(
        cli_db,
        "commission",
        "create",
        "--client",
        "1",
        "--title",
        "Vase",
        "--total",
        "100.00",
        "--actor",
        "desk",
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db, "--json", "commission", "update", "1", "--total", "120.00", "--actor", "desk"
        )
        == 0
    )
    assert _json(capsys)["deposit_due_cents"] == 6_000
    assert run_cli(cli_db, "--json", "commission", "accept", "1", "--actor", "desk") == 0
    assert _json(capsys)["status"] == "accepted"
    # Deposit unpaid: start refuses, waiver with reason allows.
    assert run_cli(cli_db, "commission", "start", "1", "--actor", "desk") == 1
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "commission",
            "start",
            "1",
            "--waive-deposit",
            "--waiver-reason",
            "trusted",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["status"] == "in_progress"


def test_commission_full_flow_cli(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    run_cli(
        cli_db, "member", "add", "--name", "Ada", "--email", "ada@example.org", "--actor", "desk"
    )
    capsys.readouterr()
    run_cli(
        cli_db,
        "commission",
        "create",
        "--client",
        "1",
        "--title",
        "Vase",
        "--total",
        "100.00",
        "--actor",
        "desk",
    )
    capsys.readouterr()
    assert run_cli(cli_db, "commission", "accept", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "commission",
            "pay",
            "1",
            "--amount",
            "50.00",
            "--request-id",
            "p1",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    # Retry replays instead of double-paying.
    assert (
        run_cli(
            cli_db,
            "commission",
            "pay",
            "1",
            "--amount",
            "50.00",
            "--request-id",
            "p1",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "commission", "money", "1") == 0
    assert _json(capsys)["paid_cents"] == 5_000
    assert run_cli(cli_db, "commission", "start", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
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
    assert run_cli(cli_db, "commission", "link-piece", "1", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "commission",
            "ready",
            "1",
            "--allow-short",
            "--short-reason",
            "still drying",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["status"] == "ready"
    assert run_cli(cli_db, "commission", "deliver", "1", "--actor", "desk") == 1
    capsys.readouterr()
    run_cli(cli_db, "commission", "pay", "1", "--amount", "50.00", "--actor", "desk")
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "commission", "deliver", "1", "--actor", "desk") == 0
    assert _json(capsys)["status"] == "delivered"
