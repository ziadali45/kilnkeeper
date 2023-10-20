import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "studio.db")


def run(db: str, *argv: str) -> int:
    return main(["--db", db, *argv])


def test_init_member_resource_flow(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db, "init") == 0
    assert (
        run(
            db,
            "--json",
            "member",
            "add",
            "--name",
            "Ada Lovelace",
            "--email",
            "ada@example.org",
            "--actor",
            "front-desk",
        )
        == 0
    )
    out = capsys.readouterr().out
    member = json.loads(out[out.index("{") :])
    assert member["email"] == "ada@example.org"

    assert (
        run(
            db,
            "resource",
            "add",
            "--kind",
            "wheel",
            "--name",
            "Wheel 1",
            "--hourly-rate",
            "6.00",
            "--actor",
            "front-desk",
        )
        == 0
    )
    assert run(db, "member", "list") == 0
    assert "Ada Lovelace" in capsys.readouterr().out


def test_missing_database_is_exit_2(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db, "member", "list") == 2
    assert "does not exist" in capsys.readouterr().err


def test_conflict_is_exit_1_with_json_error(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    run(db, "init")
    argv = (
        "member",
        "add",
        "--name",
        "Ada",
        "--email",
        "ada@example.org",
        "--actor",
        "desk",
    )
    assert run(db, *argv) == 0
    capsys.readouterr()
    assert main(["--db", db, "--json", *argv]) == 1
    error = json.loads(capsys.readouterr().err)
    assert error["error"]["code"] == "conflict"
