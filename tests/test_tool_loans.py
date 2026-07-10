"""Tool library: catalogue, checkout, return, lost and found."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.store import Store
from kilnkeeper.tool_checkout import checkout, extend_loan
from kilnkeeper.tool_loans import add_tool, set_tool_status
from kilnkeeper.tool_model import get_tool, list_loans, list_tools
from kilnkeeper.tool_return import mark_found, mark_lost, return_loan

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


def test_checkout_charges_deposit_and_blocks_overdue_borrower(store: Store) -> None:
    member_id = _member(store)
    tool_id = _tool(store)
    other_id = _tool(store, "BAND-02")
    loan = checkout(store, tool_id, member_id, actor="desk", now=NOW)
    assert loan.due_at == "2027-03-08T10:00:00Z"
    assert get_tool(store, tool_id).status == "on_loan"
    assert member_balance_cents(store, member_id) == 3000
    with pytest.raises(ConflictError):
        checkout(store, tool_id, member_id, actor="desk", now=NOW)
    late = NOW + timedelta(days=8)
    with pytest.raises(ConflictError) as caught:
        checkout(store, other_id, member_id, actor="desk", now=late)
    assert caught.value.details["loan_id"] == loan.id
    extended = extend_loan(store, loan.id, new_due_at=NOW + timedelta(days=14), actor="desk")
    assert extended.due_at == "2027-03-15T10:00:00Z"
    with pytest.raises(ValidationError):
        extend_loan(store, loan.id, new_due_at=NOW + timedelta(days=14), actor="desk")


def test_return_settles_overdue_damage_and_deposit_gross(store: Store) -> None:
    member_id = _member(store)
    tool_id = _tool(store)
    loan = checkout(store, tool_id, member_id, actor="desk", now=NOW)
    returned = return_loan(
        store,
        loan.id,
        actor="desk",
        condition_in="damaged",
        damage_fee_cents=2000,
        now=NOW + timedelta(days=10, hours=1),
        note="cracked rim",
    )
    assert returned.overdue_days == 4
    assert returned.overdue_fee_cents == 1000
    assert get_tool(store, tool_id).status == "out_of_service"
    # deposit 3000 + overdue 1000 + damage 2000 - deposit refund 3000
    assert member_balance_cents(store, member_id) == 3000
    with pytest.raises(StateTransitionError):
        return_loan(store, loan.id, actor="desk", condition_in="good", now=NOW)
    assert len(list_loans(store, status="returned")) == 1


def test_lost_then_found_nets_to_zero(store: Store) -> None:
    member_id = _member(store)
    tool_id = _tool(store)
    loan = checkout(store, tool_id, member_id, actor="desk", now=NOW)
    lost = mark_lost(
        store, loan.id, actor="desk", reason="not returned", now=NOW + timedelta(days=20)
    )
    assert lost.status == "lost"
    assert get_tool(store, tool_id).status == "lost"
    # deposit 3000 + replacement 12000 - deposit refund 3000
    assert member_balance_cents(store, member_id) == 12000
    found = mark_found(store, tool_id, actor="desk", condition="fair")
    assert found.id == loan.id
    assert get_tool(store, tool_id).status == "out_of_service"
    assert member_balance_cents(store, member_id) == 0
    with pytest.raises(StateTransitionError):
        mark_found(store, tool_id, actor="desk", condition="fair")
