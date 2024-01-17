from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from kilnkeeper.cli import main
from kilnkeeper.store import Store


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[Store]:
    opened = Store.open(tmp_path / "studio.db", create=True)
    yield opened
    opened.close()


@pytest.fixture()
def memory_store() -> Iterator[Store]:
    opened = Store.open(":memory:", create=True)
    yield opened
    opened.close()


def run_cli(db: str, *argv: str) -> int:
    """Invoke the CLI against ``db`` exactly as a shell user would."""
    return main(["--db", db, *argv])


def add_member_cli(
    db: str, *, name: str = "Ada", email: str = "ada@example.org", actor: str = "desk"
) -> int:
    return run_cli(db, "member", "add", "--name", name, "--email", email, "--actor", actor)


@pytest.fixture()
def cli_db(tmp_path: Path) -> str:
    """An initialised studio database path for CLI tests."""
    path = str(tmp_path / "studio.db")
    assert run_cli(path, "init") == 0
    return path


@pytest.fixture()
def cli_db_with_member(cli_db: str) -> str:
    """An initialised database with member 1 (Ada) already added."""
    assert add_member_cli(cli_db) == 0
    return cli_db
