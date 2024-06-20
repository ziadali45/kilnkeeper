import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


def run_cli(db: str, *argv: str) -> int:
    return main(["--db", db, *argv])


def test_import_export_cli_exit_codes(
    cli_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "members.csv"
    source.write_text("name,email\nAda,ada@example.org\nBad,not-an-email\n", encoding="utf-8")
    code = run_cli(cli_db, "import", "members", "--file", str(source), "--actor", "desk")
    assert code == 1
    out = capsys.readouterr().out
    assert "created=1" in out and "failed=1" in out

    destination = tmp_path / "out.json"
    assert run_cli(cli_db, "export", "members", "--out", str(destination), "--actor", "desk") == 0
    capsys.readouterr()
    document = json.loads(destination.read_text(encoding="utf-8"))
    assert document["members"][0]["email"] == "ada@example.org"
    # Overwrite without --force is a conflict (exit 1).
    assert run_cli(cli_db, "export", "members", "--out", str(destination), "--actor", "desk") == 1
    capsys.readouterr()
    # Stdout export is the file itself; combined with --json it refuses.
    assert (
        run_cli(
            cli_db,
            "export",
            "members",
            "--out",
            "-",
            "--format",
            "csv",
            "--actor",
            "desk",
        )
        == 0
    )
    assert "ada@example.org" in capsys.readouterr().out
    assert (
        run_cli(
            cli_db,
            "--json",
            "export",
            "members",
            "--out",
            "-",
            "--format",
            "csv",
            "--actor",
            "desk",
        )
        == 2
    )
    capsys.readouterr()


def test_import_missing_file_and_bad_header_exit_2(
    cli_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        run_cli(
            cli_db,
            "import",
            "members",
            "--file",
            str(tmp_path / "nope.csv"),
            "--actor",
            "desk",
        )
        == 2
    )
    capsys.readouterr()
    bad = tmp_path / "bad.csv"
    bad.write_text("name,emial\nAda,ada@example.org\n", encoding="utf-8")
    assert run_cli(cli_db, "import", "members", "--file", str(bad), "--actor", "desk") == 2
    capsys.readouterr()
