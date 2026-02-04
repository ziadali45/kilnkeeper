from __future__ import annotations

import pytest

from kilnkeeper.cli import main
from kilnkeeper.members import create_member
from kilnkeeper.metrics import prometheus_metrics
from kilnkeeper.store import Store


def test_prometheus_metrics(memory_store: Store) -> None:
    create_member(memory_store, name="Ada", email="ada@example.org", actor="desk")
    text = prometheus_metrics(memory_store)
    assert "# TYPE kilnkeeper_stats gauge" in text
    assert "kilnkeeper_members_by_status_active 1" in text
    assert "ada@example.org" not in text
    for line in text.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition(" ")
            assert name.replace("_", "").isalnum()
            float(value)


def test_metrics_cli_requires_prometheus(
    tmp_path: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "studio.db")  # type: ignore[operator]
    assert main(["--db", db, "init"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "metrics"]) == 2
    capsys.readouterr()
    assert main(["--db", db, "metrics", "--prometheus"]) == 0
    assert "kilnkeeper_members_by_status_active 0" in capsys.readouterr().out
