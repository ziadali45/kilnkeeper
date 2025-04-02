"""End-to-end: one studio week across the major subsystems."""

from __future__ import annotations

import json
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def _ok(cli_db: str, capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, object]:
    assert run_cli(cli_db, "--json", *args) == 0, args
    return _json(capsys)


def test_studio_week(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    member = _ok(
        cli_db,
        capsys,
        "member",
        "add",
        "--name",
        "Ada",
        "--email",
        "ada@example.org",
        "--actor",
        "desk",
    )
    member_id = str(member["id"])
    wheel = _ok(
        cli_db,
        capsys,
        "resource",
        "add",
        "--kind",
        "wheel",
        "--name",
        "Wheel 1",
        "--hourly-rate",
        "12.00",
        "--actor",
        "desk",
    )
    plan = _ok(
        cli_db,
        capsys,
        "plan",
        "add",
        "--name",
        "Monthly",
        "--price",
        "90.00",
        "--period-days",
        "30",
        "--wheel-minutes",
        "600",
        "--actor",
        "desk",
    )
    _ok(
        cli_db,
        capsys,
        "promo",
        "add",
        "--name",
        "Join",
        "--code",
        "JOIN10",
        "--percent",
        "10",
        "--scope",
        "membership",
        "--actor",
        "desk",
    )
    issued = _ok(
        cli_db,
        capsys,
        "gift",
        "issue",
        "--amount",
        "81.00",
        "--method",
        "card",
        "--actor",
        "desk",
    )
    period = _ok(
        cli_db,
        capsys,
        "membership",
        "sell",
        "--member",
        member_id,
        "--plan",
        str(plan["id"]),
        "--starts-at",
        "2027-02-20T09:00:00Z",
        "--promo",
        "JOIN10",
        "--gift-card",
        str(issued["code"]),
        "--actor",
        "desk",
    )
    assert period["price_cents"] == 8100
    assert period["promo_discount_cents"] == 900
    balance = _ok(cli_db, capsys, "billing", "balance", member_id)
    assert balance["balance_cents"] == 0
    booking = _ok(
        cli_db,
        capsys,
        "booking",
        "create",
        "--member",
        member_id,
        "--resource",
        str(wheel["id"]),
        "--start",
        "2027-03-01T09:00:00Z",
        "--end",
        "2027-03-01T11:00:00Z",
        "--actor",
        "desk",
    )
    assert booking["covered_minutes"] == 120
    assert booking["price_cents"] == 0
    doctor = _ok(cli_db, capsys, "doctor")
    assert doctor["status"] in ("ok", "warn")
    gift_report = _ok(cli_db, capsys, "report", "gift-cards")
    assert gift_report["outstanding_liability_cents"] == 0
    promo_report = _ok(cli_db, capsys, "report", "promos")
    rules = cast("list[dict[str, object]]", promo_report["rules"])
    assert rules and rules[0]["discount_cents"] == 900
