import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


def run(db: str, *argv: str) -> int:
    return main(["--db", db, *argv])


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert run(path, "init") == 0
    assert (
        run(
            path,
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
    assert (
        run(
            path,
            "resource",
            "add",
            "--kind",
            "kiln",
            "--name",
            "Big Kiln",
            "--capacity",
            "4",
            "--max-temp-c",
            "1300",
            "--actor",
            "desk",
        )
        == 0
    )
    assert (
        run(
            path,
            "piece",
            "create",
            "--member",
            "1",
            "--title",
            "Mug",
            "--clay-body",
            "stoneware",
            "--weight-grams",
            "400",
            "--actor",
            "desk",
        )
        == 0
    )
    for state in ("drying", "trimmed"):
        assert run(path, "piece", "transition", "1", state, "--actor", "desk") == 0
    return path


def test_program_and_load_cycle(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert (
        run(
            db,
            "--json",
            "program",
            "create",
            "--name",
            "Bisque 04",
            "--kind",
            "bisque",
            "--target-temp-c",
            "1060",
            "--ramp-c-per-hour",
            "200",
            "--hold-minutes",
            "10",
            "--cool-minutes",
            "120",
            "--fee-per-unit",
            "2.50",
            "--actor",
            "kiln-tech",
        )
        == 0
    )
    program = json.loads(capsys.readouterr().out)
    assert program["fee_per_unit_cents"] == 250

    assert run(db, "program", "list", "--kind", "bisque") == 0
    assert "Bisque" in capsys.readouterr().out

    assert (
        run(
            db,
            "--json",
            "load",
            "plan",
            "--kiln",
            "1",
            "--program",
            "1",
            "--start",
            "2027-03-02T08:00:00Z",
            "--end",
            "2027-03-03T08:00:00Z",
            "--actor",
            "kiln-tech",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["state"] == "planned"

    assert run(db, "load", "add-piece", "1", "1", "--actor", "kiln-tech") == 0
    assert "fee_cents=250" in capsys.readouterr().out
    assert run(db, "--json", "load", "items", "1") == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert run(db, "load", "start", "1", "--actor", "kiln-tech") == 0
    assert run(db, "load", "cool", "1", "--actor", "kiln-tech") == 0
    capsys.readouterr()
    assert run(db, "--json", "load", "unload", "1", "--actor", "kiln-tech") == 0
    assert json.loads(capsys.readouterr().out)["state"] == "unloaded"

    assert run(db, "--json", "piece", "show", "1") == 0
    assert json.loads(capsys.readouterr().out)["state"] == "bisque_fired"


def test_load_remove_piece_and_cancel(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        run(
            db,
            "program",
            "create",
            "--name",
            "Bisque 04",
            "--kind",
            "bisque",
            "--target-temp-c",
            "1060",
            "--ramp-c-per-hour",
            "200",
            "--actor",
            "kiln-tech",
        )
        == 0
    )
    assert (
        run(
            db,
            "load",
            "plan",
            "--kiln",
            "1",
            "--program",
            "1",
            "--start",
            "2027-03-02T08:00:00Z",
            "--end",
            "2027-03-03T08:00:00Z",
            "--actor",
            "kiln-tech",
        )
        == 0
    )
    assert run(db, "load", "add-piece", "1", "1", "--actor", "kiln-tech") == 0
    assert run(db, "load", "remove-piece", "1", "1", "--actor", "kiln-tech") == 0
    capsys.readouterr()
    assert run(db, "--json", "piece", "show", "1") == 0
    assert json.loads(capsys.readouterr().out)["state"] == "trimmed"
    assert run(db, "load", "cancel", "1", "--actor", "kiln-tech") == 0
    assert run(db, "load", "list", "--state", "cancelled") == 0
    assert "state=cancelled" in capsys.readouterr().out


def test_load_bad_outcome_format_exit_2(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert run(db, "--json", "load", "unload", "1", "--outcome", "banana", "--actor", "t") == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "validation_error"
