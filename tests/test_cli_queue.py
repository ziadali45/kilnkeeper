from __future__ import annotations

import json
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_queue_cli_flow(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
            "resource",
            "add",
            "--kind",
            "kiln",
            "--name",
            "Kiln 1",
            "--capacity",
            "4",
            "--max-temp-c",
            "1300",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "program",
            "create",
            "--name",
            "Bisque",
            "--kind",
            "bisque",
            "--target-temp-c",
            "1000",
            "--ramp-c-per-hour",
            "200",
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
            "piece",
            "create",
            "--member",
            "1",
            "--title",
            "Mug",
            "--clay-body",
            "stoneware",
            "--weight-grams",
            "300",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    for state in ("drying", "trimmed"):
        assert run_cli(cli_db, "piece", "transition", "1", state, "--actor", "desk") == 0
        capsys.readouterr()
    # Empty suggestion is exit 1, not an error.
    assert run_cli(cli_db, "queue", "suggest", "--kiln", "1", "--program", "1") == 1
    capsys.readouterr()
    assert (
        run_cli(
            cli_db,
            "--json",
            "queue",
            "enqueue",
            "1",
            "--kind",
            "bisque",
            "--program",
            "1",
            "--priority",
            "rush",
            "--rush-fee",
            "5.00",
            "--actor",
            "desk",
        )
        == 0
    )
    entry = _json(capsys)
    assert entry["status"] == "waiting"
    assert entry["position"] == 1
    assert run_cli(cli_db, "--json", "queue", "list", "--status", "waiting") == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert run_cli(cli_db, "--json", "queue", "suggest", "--kiln", "1", "--program", "1") == 0
    suggestion = _json(capsys)
    assert suggestion["pieces_suggested"] == 1
    assert run_cli(cli_db, "--json", "queue", "eta", "1") == 0
    eta = _json(capsys)
    assert eta["is_estimate"] is True
    assert eta["eta_start"] is not None
    assert run_cli(cli_db, "--json", "report", "firing-queue") == 0
    report = _json(capsys)
    assert report["waiting_entries"] == 1
    assert report["pending_rush_fee_cents"] == 500
    assert run_cli(cli_db, "queue", "cancel", "1", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "queue", "sweep", "--actor", "desk") == 0
