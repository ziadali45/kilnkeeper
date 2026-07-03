"""Tool library: catalogue, checkout, return, lost and found."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kilnkeeper.errors import ConflictError
from kilnkeeper.members import create_member
from kilnkeeper.store import Store
from kilnkeeper.tool_loans import add_tool, set_tool_status
from kilnkeeper.tool_model import get_tool, list_tools

NOW = datetime(2027, 3, 1, 10, 0, tzinfo=timezone.utc)


def _member(store: Store) -> int:
    return create_member(store, name="Ada", email="ada@example.org", actor="desk").id


def _tool(store: Store, code: str = "BAND-01") -> int:
    return add_tool(
        store,
        code=code,
        name="Banding wheel",
        category="wheel_accessory",
        replacement_value_cents=12000,
        deposit_cents=3000,
        daily_overdue_fee_cents=250,
        actor="desk",
    ).id


def test_add_tool_defaults_and_duplicate(store: Store) -> None:
    tool_id = _tool(store)
    tool = get_tool(store, tool_id)
    assert tool.status == "available"
    assert tool.to_dict()["replacement_value"] == "120.00"
    with pytest.raises(ConflictError):
        _tool(store, "band-01")
    damaged = add_tool(
        store,
        code="RIB-01",
        name="Rib",
        category="hand_tool",
        replacement_value_cents=500,
        condition="broken",
        actor="desk",
    )
    assert damaged.status == "out_of_service"
    with pytest.raises(ConflictError):
        set_tool_status(store, damaged.id, "available", actor="desk")
    repaired = set_tool_status(store, damaged.id, "available", condition="fair", actor="desk")
    assert repaired.status == "available" and repaired.condition == "fair"
    assert [t.code for t in list_tools(store, status="available")] == ["BAND-01", "RIB-01"]
