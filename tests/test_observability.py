import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert main(["--db", path, "init"]) == 0
    return path


def test_default_run_silent_on_stderr(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["--db", db, "member", "list"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""


def test_json_logs_allowlisted_and_stdout_clean(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    code = main(
        [
            "--db",
            db,
            "--json",
            "--verbose",
            "--log-format",
            "json",
            "member",
            "add",
            "--name",
            "Ada",
            "--email",
            "ada@example.org",
            "--actor",
            "desk",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["email"] == "ada@example.org"
    lines = [json.loads(line) for line in captured.err.splitlines() if line.strip()]
    events = [line["event"] for line in lines]
    assert "command.finished" in events
    assert "ada@example.org" not in captured.err
    for line in lines:
        assert set(line) <= {
            "ts",
            "level",
            "event",
            "run_id",
            "command",
            "subcommand",
            "actor",
            "action",
            "entity",
            "entity_id",
            "error_code",
            "exit_status",
            "duration_ms",
            "schema_version",
            "created",
        }


def test_mutation_committed_logged_without_pii(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    code = main(
        [
            "--db",
            db,
            "--verbose",
            "--log-format",
            "json",
            "member",
            "add",
            "--name",
            "Ada",
            "--email",
            "ada@example.org",
            "--actor",
            "desk",
        ]
    )
    assert code == 0
    err = capsys.readouterr().err
    lines = [json.loads(line) for line in err.splitlines() if line.strip()]
    mutations = [line for line in lines if line["event"] == "mutation.committed"]
    assert len(mutations) == 1
    assert mutations[0]["actor"] == "desk"
    assert mutations[0]["entity"] == "member"
    assert "ada@example.org" not in err


def test_rolled_back_mutation_not_logged(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "--db",
                db,
                "member",
                "add",
                "--name",
                "Ada",
                "--email",
                "ada@example.org",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    capsys.readouterr()
    code = main(
        [
            "--db",
            db,
            "--verbose",
            "--log-format",
            "json",
            "member",
            "add",
            "--name",
            "Ada Two",
            "--email",
            "ada@example.org",
            "--actor",
            "desk",
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "mutation.committed" not in err


def test_conflicting_verbosity_flags_exit_2(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db, "--verbose", "--quiet", "member", "list"]) == 2
    assert main(["--db", db, "--verbose", "--log-level", "DEBUG", "member", "list"]) == 2


def test_unwritable_log_file_exit_2_before_db(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_db = str(tmp_path / "nope.db")
    code = main(
        [
            "--db",
            missing_db,
            "--log-file",
            str(tmp_path / "no-dir" / "x.log"),
            "member",
            "list",
        ]
    )
    assert code == 2
    assert not Path(missing_db).exists()
