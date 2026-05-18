import json
from pathlib import Path

import pytest

from kilnkeeper.cli import main


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "studio.db")
    assert main(["--db", path, "init"]) == 0
    return path


def test_stats_empty_db_null_ratios(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["--db", db, "--json", "stats", "--as-of", "2027-01-31T00:00:00Z"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["window"] == {"from": "2027-01-01T00:00:00Z", "to": "2027-01-31T00:00:00Z"}
    assert report["members"]["by_status"] == {"active": 0, "paused": 0, "left": 0}
    assert report["bookings"]["no_show_rate_bp"] is None
    assert report["kilns"]["mean_fill_bp"] is None
    assert report["billing"]["outstanding_cents"] == 0


def test_stats_counts_member(db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
    assert main(["--db", db, "--json", "stats", "--as-of", "2027-01-15T00:00:00Z"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["members"]["by_status"]["active"] == 1
    assert report["members"]["joined_in_window"] == 1


def test_stats_reversed_window_exit_2(db: str) -> None:
    assert main(["--db", db, "stats", "--from", "2027-02-01", "--to", "2027-01-01"]) == 2


def test_stats_labels_current_state(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["--db", db, "--json", "stats", "--as-of", "2020-01-01T00:00:00Z"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "current state" in report["current_state_note"]
