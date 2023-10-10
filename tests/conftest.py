from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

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
