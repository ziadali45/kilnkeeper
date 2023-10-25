import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert main(["--db", path, "init"]) == 0
    assert (
        main(
            [
                "--db",
                path,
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
    return path


def create_piece(db: str) -> int:
    return main(
        [
            "--db",
            db,
            "--json",
            "piece",
            "create",
            "--member",
            "1",
            "--title",
            "Speckled mug",
            "--clay-body",
            "stoneware",
            "--weight-grams",
            "420",
            "--actor",
            "desk",
        ]
    )


def test_piece_create_transition_history(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert create_piece(db) == 0
    piece = json.loads(capsys.readouterr().out)
    assert piece["state"] == "thrown"

    assert main(["--db", db, "piece", "transition", "1", "drying", "--actor", "desk"]) == 0
    assert "state=drying" in capsys.readouterr().out

    assert main(["--db", db, "--json", "piece", "history", "1"]) == 0
    history = json.loads(capsys.readouterr().out)
    assert [event["to_state"] for event in history] == ["thrown", "drying"]

    assert main(["--db", db, "--json", "piece", "counts"]) == 0
    assert json.loads(capsys.readouterr().out)["drying"] == 1


def test_piece_illegal_transition_exit_1(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert create_piece(db) == 0
    capsys.readouterr()
    assert main(["--db", db, "--json", "piece", "transition", "1", "ready", "--actor", "desk"]) == 1
    error = json.loads(capsys.readouterr().err)
    assert error["error"]["code"] == "invalid_state_transition"
    assert error["error"]["details"]["allowed"] == ["drying", "cracked", "discarded"]


def test_piece_list_and_show(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert create_piece(db) == 0
    capsys.readouterr()
    assert main(["--db", db, "piece", "list", "--member", "1"]) == 0
    assert "Speckled" in capsys.readouterr().out
    assert main(["--db", db, "--json", "piece", "show", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "Speckled mug"
    assert main(["--db", db, "piece", "show", "99"]) == 1
