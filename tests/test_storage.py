"""Storage rentals: units, assignments, renewals, overdue, release."""

from __future__ import annotations

from datetime import date

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.storage import create_unit, reprice_unit, set_unit_status
from kilnkeeper.storage_assign import (
    add_months,
    assign_unit,
    list_overdue,
    release_assignment,
    renew_assignment,
)
from kilnkeeper.storage_model import find_unit_by_code, get_unit, list_units
from kilnkeeper.storage_overdue import assess_overdue
from kilnkeeper.store import Store


def _member(store: Store, email: str = "ada@example.org") -> int:
    return create_member(store, name="Ada", email=email, actor="desk").id


def _unit(store: Store, code: str = "L-01") -> int:
    return create_unit(
        store,
        code=code,
        kind="locker",
        monthly_fee_cents=1500,
        deposit_cents=5000,
        actor="desk",
        location="North wall",
        size_label="30x30",
    ).id


def test_create_unit_normalises_code_and_snapshots_terms(store: Store) -> None:
    unit_id = _unit(store, " l-01 ")
    unit = get_unit(store, unit_id)
    assert unit.code == "L-01"
    assert unit.kind == "locker"
    assert unit.monthly_fee_cents == 1500
    assert unit.deposit_cents == 5000
    assert unit.status == "active"
    assert unit.to_dict()["monthly_fee"] == "15.00"
    assert find_unit_by_code(store, "l-01") == unit
    assert find_unit_by_code(store, "L-99") is None


def test_create_unit_rejects_duplicate_code_case_insensitively(store: Store) -> None:
    _unit(store)
    with pytest.raises(ConflictError) as caught:
        _unit(store, "l-01")
    assert caught.value.details["unit_id"] == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"code": "  ", "kind": "locker", "monthly_fee_cents": 100},
        {"code": "L 01", "kind": "locker", "monthly_fee_cents": 100},
        {"code": "X" * 33, "kind": "locker", "monthly_fee_cents": 100},
        {"code": "L-02", "kind": "closet", "monthly_fee_cents": 100},
        {"code": "L-02", "kind": "locker", "monthly_fee_cents": -1},
        {"code": "L-02", "kind": "locker", "monthly_fee_cents": 100, "deposit_cents": -5},
    ],
)
def test_create_unit_validation(store: Store, kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        create_unit(store, actor="desk", **kwargs)  # type: ignore[arg-type]


def test_list_units_filters_and_pages(store: Store) -> None:
    _unit(store, "L-02")
    _unit(store, "L-01")
    create_unit(store, code="S-01", kind="shelf", monthly_fee_cents=800, actor="desk")
    assert [unit.code for unit in list_units(store)] == ["L-01", "L-02", "S-01"]
    assert [unit.code for unit in list_units(store, kind="shelf")] == ["S-01"]
    assert [unit.code for unit in list_units(store, limit=1, offset=1)] == ["L-02"]
    with pytest.raises(ValidationError):
        list_units(store, kind="closet")
    with pytest.raises(NotFoundError):
        get_unit(store, 999)


def test_add_months_clamps_to_short_months() -> None:
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert add_months(date(2027, 12, 15), 2) == date(2028, 2, 15)
    with pytest.raises(ValidationError):
        add_months(date(2027, 1, 1), -1)


def test_assign_charges_fee_and_deposit_and_snapshots(store: Store) -> None:
    member_id = _member(store)
    unit_id = _unit(store)
    assignment = assign_unit(
        store, unit_id, member_id, starts_on=date(2027, 1, 31), months=3, actor="desk"
    )
    assert assignment.ends_on == "2027-04-30"
    assert assignment.monthly_fee_cents == 1500
    assert member_balance_cents(store, member_id) == 3 * 1500 + 5000
    reprice_unit(store, unit_id, monthly_fee_cents=2000, deposit_cents=6000, actor="desk")
    assert assignment.monthly_fee_cents == 1500
    with pytest.raises(ConflictError):
        assign_unit(store, unit_id, member_id, starts_on=date(2027, 2, 1), months=1, actor="desk")
    with pytest.raises(ConflictError):
        set_unit_status(store, unit_id, "retired", actor="desk")


def test_renew_extends_at_snapshot_fee(store: Store) -> None:
    member_id = _member(store)
    unit_id = _unit(store)
    assignment = assign_unit(
        store, unit_id, member_id, starts_on=date(2027, 1, 15), months=2, actor="desk"
    )
    renewed = renew_assignment(store, assignment.id, months=1, actor="desk")
    assert renewed.ends_on == "2027-04-15"
    assert member_balance_cents(store, member_id) == 3 * 1500 + 5000
    with pytest.raises(ValidationError):
        renew_assignment(store, assignment.id, months=25, actor="desk")


def test_release_credits_unused_months_and_deposit(store: Store) -> None:
    member_id = _member(store)
    unit_id = _unit(store)
    assignment = assign_unit(
        store, unit_id, member_id, starts_on=date(2027, 1, 15), months=6, actor="desk"
    )
    released = release_assignment(
        store,
        assignment.id,
        released_on=date(2027, 3, 20),
        actor="desk",
        damage_fee_cents=1200,
    )
    assert released.status == "released"
    # 3 whole unused months (Mar20->Jun20 <= Jul15; Jul20 > Jul15)
    # credit 3*1500 + (5000-1200); balance = 6*1500+5000-8300.
    assert member_balance_cents(store, member_id) == 5700
    with pytest.raises(ConflictError):
        release_assignment(store, assignment.id, released_on=date(2027, 3, 21), actor="desk")


def test_cancel_before_start_voids_charges(store: Store) -> None:
    member_id = _member(store)
    unit_id = _unit(store)
    assignment = assign_unit(
        store, unit_id, member_id, starts_on=date(2027, 6, 1), months=2, actor="desk"
    )
    cancelled = release_assignment(
        store, assignment.id, released_on=date(2027, 5, 20), actor="desk"
    )
    assert cancelled.status == "cancelled"
    assert member_balance_cents(store, member_id) == 0


def test_overdue_assessment_charges_unassessed_span_once(store: Store) -> None:
    member_id = _member(store)
    unit_id = _unit(store)
    assignment = assign_unit(
        store, unit_id, member_id, starts_on=date(2027, 1, 1), months=1, actor="desk"
    )
    overdue = list_overdue(store, as_of=date(2027, 2, 11))
    assert overdue[0]["days_overdue"] == 10
    assert overdue[0]["daily_fee_cents"] == 50
    first = assess_overdue(store, assignment.id, through_on=date(2027, 2, 11), actor="desk")
    assert first["fee_cents"] == 500
    again = assess_overdue(store, assignment.id, through_on=date(2027, 2, 11), actor="desk")
    assert again["assessed"] is False
    later = assess_overdue(store, assignment.id, through_on=date(2027, 2, 16), actor="desk")
    assert later["fee_cents"] == 250
    assert member_balance_cents(store, member_id) == 1500 + 5000 + 750
