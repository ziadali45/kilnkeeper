import pytest

from kilnkeeper.cli import main


def run(db: str, *argv: str) -> int:
    return main(["--db", db, *argv])


def test_report_cli_commands(cli_db_with_member: str, capsys: pytest.CaptureFixture[str]) -> None:
    for command in ("utilisation", "revenue", "pieces", "kilns", "members"):
        assert run(cli_db_with_member, "--json", "report", command) == 0
        out = capsys.readouterr().out
        assert f'"report": "{command}"' in out
    assert (
        run(
            cli_db_with_member,
            "report",
            "revenue",
            "--from",
            "2027-04-01",
            "--to",
            "2027-03-01",
        )
        == 2
    )
    capsys.readouterr()
    assert (
        run(
            cli_db_with_member,
            "--json",
            "report",
            "utilisation",
            "--from",
            "2027-03-01",
            "--to",
            "2027-04-01",
        )
        == 0
    )
    assert '"from": "2027-03-01T00:00:00Z"' in capsys.readouterr().out
