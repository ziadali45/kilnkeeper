from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.materials import create_material, retire_material
from kilnkeeper.purchase_orders import (
    add_line,
    create_purchase_order,
    get_purchase_order,
    list_lines,
    list_purchase_orders,
    remove_line,
    update_draft_order,
)
from kilnkeeper.store import Store
from kilnkeeper.suppliers import create_supplier, deactivate_supplier, record_quote

ACTOR = "desk"
KG = 1_000_000


def _supplier_and_material(store: Store) -> tuple[int, int]:
    supplier = create_supplier(store, name="Clay Works", actor=ACTOR)
    material = create_material(store, name="Stoneware clay", actor=ACTOR)
    return supplier.id, material.id


def test_draft_order_and_lines(memory_store: Store) -> None:
    supplier_id, material_id = _supplier_and_material(memory_store)
    record_quote(memory_store, supplier_id, material_id, unit_cost_cents_per_kg=120, actor=ACTOR)
    order = create_purchase_order(memory_store, supplier_id, actor=ACTOR, expected_on="2027-01-10")
    assert order.status == "draft"
    line = add_line(memory_store, order.id, material_id, ordered_mg=25 * KG, actor=ACTOR)
    # Expected cost snapshots the latest quote: 25 kg at 120 cents/kg.
    assert line.expected_unit_cost_cents_per_kg == 120
    assert line.expected_cents == 3000
    assert line.received_mg == 0
    assert line.remaining_mg == 25 * KG
    explicit = add_line(
        memory_store,
        order.id,
        material_id,
        ordered_mg=KG // 2,
        actor=ACTOR,
        expected_unit_cost_cents_per_kg=101,
    )
    # Half-up: 0.5 kg at 101 cents/kg = 50.5 -> 51.
    assert explicit.expected_cents == 51
    assert len(list_lines(memory_store, order.id)) == 2
    remove_line(memory_store, order.id, explicit.id, actor=ACTOR)
    assert [entry.id for entry in list_lines(memory_store, order.id)] == [line.id]
    updated = update_draft_order(
        memory_store, order.id, actor=ACTOR, notes="rush", clear_expected_on=True
    )
    assert updated.notes == "rush"
    assert updated.expected_on is None
    assert get_purchase_order(memory_store, order.id) == updated
    assert [o.id for o in list_purchase_orders(memory_store, status="draft")] == [order.id]


def test_order_guards(memory_store: Store) -> None:
    supplier_id, _material_id = _supplier_and_material(memory_store)
    deactivate_supplier(memory_store, supplier_id, actor=ACTOR)
    with pytest.raises(ConflictError):
        create_purchase_order(memory_store, supplier_id, actor=ACTOR)
    with pytest.raises(NotFoundError):
        get_purchase_order(memory_store, 999)
    with pytest.raises(ValidationError):
        list_purchase_orders(memory_store, status="shipped")


def test_line_guards(memory_store: Store) -> None:
    supplier_id, material_id = _supplier_and_material(memory_store)
    order = create_purchase_order(memory_store, supplier_id, actor=ACTOR)
    with pytest.raises(ValidationError):
        add_line(memory_store, order.id, material_id, ordered_mg=0, actor=ACTOR)
    retire_material(memory_store, material_id, actor=ACTOR)
    with pytest.raises(ConflictError):
        add_line(memory_store, order.id, material_id, ordered_mg=KG, actor=ACTOR)
    with pytest.raises(NotFoundError):
        remove_line(memory_store, order.id, 999, actor=ACTOR)
