"""Payment plan CLI: create, pay, report round trip."""

from __future__ import annotations

import json

import pytest

from conftest import run_cli as run


def _json(db: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    assert run(db, "--json", *argv) == 0
    return json.loads(capsys.readouterr().out)


def test_payment_plan_cli_round_trip(
    cli_db_with_member: str, capsys: pytest.CaptureFixture[str]
) -> None:
    db = cli_db_with_member
    _json(
        db,
        capsys,
        "billing",
        "charge",
        "--member",
        "1",
        "--amount",
        "90.00",
        "--description",
        "Balance",
        "--actor",
        "desk",
    )
    plan = _json(
        db,
        capsys,
        "payment-plan",
        "create",
        "--member",
        "1",
        "--instalments",
        "3",
        "--interval",
        "monthly",
        "--first-due",
        "2027-06-01",
        "--actor",
        "desk",
    )
    assert isinstance(plan, dict) and plan["outstanding_cents"] == 9000
    paid = _json(db, capsys, "payment-plan", "pay", "1", "--amount", "30.00", "--actor", "desk")
    assert isinstance(paid, dict)
    shown = _json(db, capsys, "payment-plan", "show", "1")
    assert isinstance(shown, dict) and shown["outstanding_cents"] == 6000
    report = _json(db, capsys, "report", "payment-plans")
    assert isinstance(report, dict) and report["live_plans"] == 1
    swept = _json(db, capsys, "payment-plan", "sweep", "--actor", "desk")
    assert isinstance(swept, dict) and swept["fees_assessed"] == 0
