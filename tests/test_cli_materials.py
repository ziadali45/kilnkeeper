"""Material CLI through main(): grams parsing, JSON, exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert main(["--db", path, "init"]) == 0
    return path


def test_material_flow(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "--db",
                db,
                "--json",
                "material",
                "add",
                "--name",
                "Silica",
                "--reorder-grams",
                "5000",
                "--hazard",
                "silica_dust",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    material = json.loads(capsys.readouterr().out)
    assert material["reorder_threshold_mg"] == 5_000_000

    assert (
        main(
            [
                "--db",
                db,
                "material",
                "purchase",
                str(material["id"]),
                "--grams",
                "10000",
                "--cost",
                "10.00",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                db,
                "material",
                "waste",
                str(material["id"]),
                "--grams",
                "250.5",
                "--note",
                "spilled",
                "--actor",
                "desk",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["--db", db, "--json", "material", "stock", str(material["id"])]) == 0
    stock = json.loads(capsys.readouterr().out)
    assert stock["balance_mg"] == 10_000_000 - 250_500
    assert len(stock["movements"]) == 2


def test_fractional_milligrams_refused(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", db, "material", "add", "--name", "Kaolin", "--actor", "desk"]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                db,
                "material",
                "purchase",
                "1",
                "--grams",
                "0.0001",
                "--cost",
                "1.00",
                "--actor",
                "desk",
            ]
        )
        == 2
    )
    assert "fractional milligrams" in capsys.readouterr().err
