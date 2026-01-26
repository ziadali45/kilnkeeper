from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import cast

import pytest

from conftest import run_cli


def _json(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(capsys.readouterr().out))


def test_notify_cli_flow(cli_db: str, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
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
    assert run_cli(cli_db, "--json", "notify", "template", "show", "piece_ready") == 0
    assert _json(capsys)["is_default"] is True
    assert (
        run_cli(
            cli_db,
            "--json",
            "notify",
            "enqueue",
            "1",
            "--subject",
            "Hello",
            "--body",
            "Hi {member_name}, kiln news.",
            "--request-id",
            "manual:1",
            "--actor",
            "desk",
        )
        == 0
    )
    message = _json(capsys)
    assert message["status"] == "queued"
    out = tmp_path / "outbox.csv"
    assert run_cli(cli_db, "--json", "notify", "export", "--out", str(out), "--actor", "desk") == 0
    assert _json(capsys)["exported"] == 1
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
    assert "ada@example.org" in out.read_text()
    results = tmp_path / "results.csv"
    results.write_text(
        "dedupe_key,outcome,provider,provider_ref,error\n"
        "manual:1,sent,studio-mailer,ref-1,\n"
        "unknown:9,sent,studio-mailer,ref-2,\n"
    )
    # One bad row: partial answer, exit 1, good row still lands.
    assert (
        run_cli(cli_db, "--json", "notify", "import-results", str(results), "--actor", "desk") == 1
    )
    summary = _json(capsys)
    assert summary["sent"] == 1
    assert len(summary["errors"]) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "--json", "notify", "show", "1") == 0
    shown = _json(capsys)
    assert shown["status"] == "sent"
    assert len(shown["deliveries"]) == 1  # type: ignore[arg-type]
    assert run_cli(cli_db, "--json", "report", "notifications") == 0
    assert _json(capsys)["report"] == "notifications"
    assert run_cli(cli_db, "--json", "notify", "generate", "--dry-run") == 0
    assert _json(capsys)["dry_run"] is True
    assert run_cli(cli_db, "notify", "prefs", "set", "1", "--opt-out", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "notify", "prefs", "show", "1") == 0
    assert json.loads(capsys.readouterr().out)[0]["opted_out"] is True


def test_notify_template_cli(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(cli_db, "--json", "notify", "template", "list") == 0
    templates = json.loads(capsys.readouterr().out)
    assert {item["kind"] for item in templates} >= {"piece_ready", "manual"}
    assert (
        run_cli(
            cli_db,
            "notify",
            "template",
            "set",
            "piece_ready",
            "--subject",
            "Ready!",
            "--body",
            "Hi {member_name}, collect {piece_title}.",
            "--actor",
            "desk",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "notify", "template", "show", "piece_ready") == 0
    shown = _json(capsys)
    assert shown["subject"] == "Ready!"
    assert shown["is_default"] is False
    assert (
        run_cli(
            cli_db,
            "notify",
            "template",
            "set",
            "piece_ready",
            "--body",
            "Hi {member_name}, {unknown_variable}",
            "--actor",
            "desk",
        )
        == 2
    )
    capsys.readouterr()
    assert run_cli(cli_db, "notify", "template", "reset", "piece_ready", "--actor", "desk") == 0
    capsys.readouterr()
    assert run_cli(cli_db, "--json", "notify", "template", "show", "piece_ready") == 0
    assert _json(capsys)["is_default"] is True


def test_notify_mark_and_requeue_cli(cli_db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
            "notify",
            "enqueue",
            "1",
            "--subject",
            "Hi",
            "--body",
            "Hello {member_name}",
            "--request-id",
            "manual:cli",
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
            "notify",
            "mark-failed",
            "1",
            "--error",
            "mailbox full",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["status"] == "failed"
    assert run_cli(cli_db, "--json", "notify", "requeue", "1", "--actor", "desk") == 0
    assert _json(capsys)["status"] == "queued"
    assert (
        run_cli(
            cli_db,
            "--json",
            "notify",
            "mark-sent",
            "1",
            "--provider",
            "studio-mailer",
            "--provider-ref",
            "ref-9",
            "--actor",
            "desk",
        )
        == 0
    )
    assert _json(capsys)["status"] == "sent"
    assert run_cli(cli_db, "notify", "cancel", "1", "--actor", "desk") == 1
    capsys.readouterr()
