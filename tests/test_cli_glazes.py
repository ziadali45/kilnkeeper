import json

import pytest

from conftest import run_cli as run
from kilnkeeper.cli import main


@pytest.fixture()
def db(cli_db: str) -> str:
    return cli_db


def run_json(db: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    assert main(["--db", db, "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_glaze_flow_end_to_end(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    run(db, "member", "add", "--name", "Ada", "--email", "ada@example.org", "--actor", "desk")
    capsys.readouterr()
    material = run_json(
        db,
        capsys,
        "material",
        "add",
        "--name",
        "silica",
        "--reorder-grams",
        "500",
        "--actor",
        "desk",
    )
    assert isinstance(material, dict)
    material_id = material["id"]
    run(
        db,
        "material",
        "purchase",
        str(material_id),
        "--grams",
        "5000",
        "--cost",
        "15.00",
        "--actor",
        "desk",
    )
    capsys.readouterr()
    recipe = run_json(
        db,
        capsys,
        "glaze",
        "recipe-add",
        "--name",
        "Clear",
        "--ingredient",
        f"{material_id}:10000",
        "--food-safe",
        "--charge-markup-percent",
        "100",
        "--actor",
        "desk",
    )
    assert isinstance(recipe, dict)
    batch = run_json(
        db,
        capsys,
        "glaze",
        "mix",
        str(recipe["id"]),
        "--dry-grams",
        "1000",
        "--water-ml",
        "800",
        "--volume-ml",
        "1500",
        "--specific-gravity",
        "1.450",
        "--actor",
        "desk",
    )
    assert isinstance(batch, dict)
    assert batch["cost_cents"] == 300
    assert batch["specific_gravity_milli"] == 1450

    piece = run_json(
        db,
        capsys,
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
    assert isinstance(piece, dict)
    for state in ("drying", "trimmed", "bisque_queued", "bisque_fired"):
        run(db, "piece", "transition", str(piece["id"]), state, "--actor", "desk")
    capsys.readouterr()
    application = run_json(
        db,
        capsys,
        "glaze",
        "apply",
        "--piece",
        str(piece["id"]),
        "--batch",
        str(batch["id"]),
        "--ml",
        "100",
        "--actor",
        "desk",
    )
    assert isinstance(application, dict)
    assert application["cost_cents"] == 20
    cost = run_json(db, capsys, "piece", "cost", str(piece["id"]))
    assert isinstance(cost, dict)
    assert cost["glaze_cost_cents"] == 20
    assert cost["glaze_charged_cents"] == 40

    shown = run_json(db, capsys, "glaze", "batch-show", str(batch["id"]))
    assert isinstance(shown, dict)
    assert shown["batch"]["remaining_volume_ml"] == 1400
    assert run(db, "glaze", "batch-water", str(batch["id"]), "--ml", "100", "--actor", "desk") == 0
    capsys.readouterr()
    assert (
        run(
            db,
            "glaze",
            "void-application",
            str(application["id"]),
            "--reason",
            "wrong piece",
            "--actor",
            "desk",
        )
        == 0
    )


def test_glaze_cli_errors(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    run(db, "material", "add", "--name", "silica", "--actor", "desk")
    capsys.readouterr()
    # Base percentages do not sum to 10000: validation error, exit 2.
    assert (
        run(
            db,
            "glaze",
            "recipe-add",
            "--name",
            "Bad",
            "--ingredient",
            "1:9000",
            "--actor",
            "desk",
        )
        == 2
    )
    assert "10000" in capsys.readouterr().err
    # Malformed ingredient spec: exit 2.
    assert (
        run(db, "glaze", "recipe-add", "--name", "Bad2", "--ingredient", "x", "--actor", "desk")
        == 2
    )
    capsys.readouterr()
    # Unknown batch: not found, exit 1.
    assert run(db, "glaze", "batch-show", "999") == 1
    capsys.readouterr()
    # Low-stock listing is a valid empty answer.
    assert run(db, "material", "list", "--low-stock") == 0


def _mixed_batch(db: str, capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    run(db, "material", "add", "--name", "silica", "--actor", "desk")
    run(db, "material", "purchase", "1", "--grams", "5000", "--cost", "15.00", "--actor", "desk")
    capsys.readouterr()
    recipe = run_json(
        db,
        capsys,
        "glaze",
        "recipe-add",
        "--name",
        "Clear",
        "--ingredient",
        "1:10000",
        "--actor",
        "desk",
    )
    assert isinstance(recipe, dict)
    batch = run_json(
        db,
        capsys,
        "glaze",
        "mix",
        str(recipe["id"]),
        "--dry-grams",
        "1000",
        "--volume-ml",
        "1500",
        "--actor",
        "desk",
    )
    assert isinstance(batch, dict)
    return batch


def test_batch_ledger_cli(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    batch = _mixed_batch(db, capsys)
    batch_id = str(batch["id"])
    listed = run_json(db, capsys, "glaze", "batch-list")
    assert isinstance(listed, list) and listed[0]["id"] == batch["id"]
    steps = [
        (("batch-adjust", "--measured-ml", "1400", "--note", "measured"), 1400),
        (("batch-waste", "--ml", "100", "--note", "spilled"), 1300),
    ]
    for argv, remaining in steps:
        payload = run_json(db, capsys, "glaze", argv[0], batch_id, *argv[1:], "--actor", "desk")
        assert isinstance(payload, dict) and payload["remaining_volume_ml"] == remaining
    extended = run_json(
        db,
        capsys,
        "glaze",
        "batch-extend-expiry",
        batch_id,
        "--expires-on",
        "2099-01-01",
        "--note",
        "good",
        "--actor",
        "desk",
    )
    assert isinstance(extended, dict) and extended["expires_on"] == "2099-01-01"
    assert run_json(db, capsys, "glaze", "applications", "--batch", batch_id) == []
    discarded = run_json(
        db,
        capsys,
        "glaze",
        "batch-discard",
        batch_id,
        "--reason",
        "contaminated",
        "--actor",
        "desk",
    )
    assert isinstance(discarded, dict) and discarded["status"] == "discarded"
