from pathlib import Path

import pytest

from kilnkeeper.cli import main


def run(db: str, *argv: str) -> int:
    return main(["--db", db, *argv])


def test_backup_cli_flow(
    cli_db_with_member: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    backup = tmp_path / "backup.db"
    assert run(cli_db_with_member, "backup", "create", "--out", str(backup), "--actor", "desk") == 0
    capsys.readouterr()
    assert run(cli_db_with_member, "backup", "verify", str(backup)) == 0
    assert "ok=True" in capsys.readouterr().out
    # Restore over the live database without --force refuses (exit 1).
    assert run(cli_db_with_member, "backup", "restore", str(backup), "--actor", "desk") == 1
    capsys.readouterr()
    assert (
        run(
            cli_db_with_member,
            "backup",
            "restore",
            str(backup),
            "--force",
            "--actor",
            "desk",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "safety_backup=" in out
    assert run(cli_db_with_member, "member", "list") == 0
    assert "ada@example.org" in capsys.readouterr().out
    # Verify works even when the --db path does not exist yet.
    fresh = str(tmp_path / "fresh.db")
    assert run(fresh, "backup", "verify", str(backup)) == 0
    capsys.readouterr()
    assert run(fresh, "backup", "restore", str(backup), "--actor", "desk") == 0
    capsys.readouterr()
    assert run(fresh, "member", "list") == 0
    assert "ada@example.org" in capsys.readouterr().out
