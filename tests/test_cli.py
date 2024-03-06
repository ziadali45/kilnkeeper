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


def test_invalid_kiln_temperature_is_exit_2_not_traceback(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run(db, "init")
    code = run(
        db,
        "resource",
        "add",
        "--kind",
        "kiln",
        "--name",
        "Bad Kiln",
        "--max-temp-c",
        "0",
        "--actor",
        "desk",
    )
    assert code == 2
    assert "Traceback" not in capsys.readouterr().err


def test_member_list_pagination(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(db, "init") == 0
    for name in ("Ada", "Bea", "Cyd"):
        assert (
            run(
                db,
                "member",
                "add",
                "--name",
                name,
                "--email",
                f"{name.lower()}@example.org",
                "--actor",
                "desk",
            )
            == 0
        )
    capsys.readouterr()
    assert run(db, "--json", "member", "list", "--limit", "2") == 0
    page = json.loads(capsys.readouterr().out)
    assert [member["name"] for member in page] == ["Ada", "Bea"]
    assert run(db, "--json", "member", "list", "--limit", "2", "--offset", "2") == 0
    page = json.loads(capsys.readouterr().out)
    assert [member["name"] for member in page] == ["Cyd"]
    assert run(db, "member", "list", "--limit", "0") == 2


def test_corrupt_database_is_exit_2_not_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a sqlite database at all" * 8)
    assert main(["--db", str(corrupt), "--json", "member", "list"]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert json.loads(err)["error"]["code"] == "environment_error"
