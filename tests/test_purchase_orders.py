from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.materials import create_material, retire_material
from kilnkeeper.purchase_orders import (
    add_line,
    cancel_line,
    cancel_order,
    close_short,
    create_purchase_order,
    get_purchase_order,
    list_lines,
    list_purchase_orders,
    place_order,
    remove_line,
    update_draft_order,
)
from kilnkeeper.store import Store
from kilnkeeper.suppliers import create_supplier, deactivate_supplier, record_quote

ACTOR = "desk"
KG = 1_000_000


def _supplier_and_material(store: Store) -> tuple[int, int]:
    suffix = store.one("SELECT COUNT(*) AS n FROM suppliers")
    n = int(suffix["n"]) + 1 if suffix is not None else 1
    supplier = create_supplier(store, name=f"Clay Works {n}", actor=ACTOR)
    material = create_material(store, name=f"Stoneware clay {n}", actor=ACTOR)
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


def _placed_order(store: Store) -> tuple[int, int, int]:
    supplier_id, material_id = _supplier_and_material(store)
    order = create_purchase_order(store, supplier_id, actor=ACTOR)
    line = add_line(store, order.id, material_id, ordered_mg=10 * KG, actor=ACTOR)
    place_order(store, order.id, actor=ACTOR)
    return order.id, line.id, material_id


def test_place_order_guards(memory_store: Store) -> None:
    supplier_id, _material_id = _supplier_and_material(memory_store)
    order = create_purchase_order(memory_store, supplier_id, actor=ACTOR)
    with pytest.raises(ConflictError):
        place_order(memory_store, order.id, actor=ACTOR)
    order_id, _line_id, _mid = _placed_order(memory_store)
    placed = get_purchase_order(memory_store, order_id)
    assert placed.status == "placed"
    assert placed.placed_at is not None
    with pytest.raises(ConflictError):
        place_order(memory_store, order_id, actor=ACTOR)
    with pytest.raises(ConflictError):
        update_draft_order(memory_store, order_id, actor=ACTOR, notes="late edit")


def test_cancel_order_and_line(memory_store: Store) -> None:
    order_id, line_id, _mid = _placed_order(memory_store)
    with pytest.raises(ValidationError):
        cancel_order(memory_store, order_id, actor=ACTOR, reason=" ")
    cancelled_line = cancel_line(
        memory_store, order_id, line_id, actor=ACTOR, reason="supplier out of stock"
    )
    assert cancelled_line.cancelled_at is not None
    # Cancelling the only line cancels the order.
    assert get_purchase_order(memory_store, order_id).status == "cancelled"
    # Idempotent.
    assert cancel_line(memory_store, order_id, line_id, actor=ACTOR, reason="again").id == line_id
    other_id, _other_line, _m = _placed_order(memory_store)
    cancelled = cancel_order(memory_store, other_id, actor=ACTOR, reason="changed mind")
    assert cancelled.status == "cancelled"
    assert cancelled.cancel_reason == "changed mind"
    assert cancel_order(memory_store, other_id, actor=ACTOR, reason="again") == cancelled


def test_close_short(memory_store: Store) -> None:
    from kilnkeeper.receiving import receive_goods

    order_id, line_id, _mid = _placed_order(memory_store)
    with pytest.raises(ConflictError):
        close_short(memory_store, order_id, actor=ACTOR, reason="nothing arrived")
    receive_goods(memory_store, order_id, [(line_id, 4 * KG, 520)], actor=ACTOR)
    closed = close_short(memory_store, order_id, actor=ACTOR, reason="supplier short-shipped")
    assert closed.status == "received"
    assert closed.closed_short_at is not None
    with pytest.raises(ConflictError):
        close_short(memory_store, order_id, actor=ACTOR, reason="again")


def test_cancel_partially_received_line_closes_received(memory_store: Store) -> None:
    from kilnkeeper.receiving import receive_goods

    order_id, line_id, _mid = _placed_order(memory_store)
    receive_goods(memory_store, order_id, [(line_id, 4 * KG, 520)], actor=ACTOR)
    cancel_line(memory_store, order_id, line_id, actor=ACTOR, reason="rest unavailable")
    assert get_purchase_order(memory_store, order_id).status == "received"


def test_quote_minimum_quantity_honoured_in_snapshot(memory_store: Store) -> None:
    supplier_id, material_id = _supplier_and_material(memory_store)
    record_quote(
        memory_store,
        supplier_id,
        material_id,
        unit_cost_cents_per_kg=80,
        actor=ACTOR,
        min_quantity_mg=100 * KG,
    )
    order = create_purchase_order(memory_store, supplier_id, actor=ACTOR)
    small = add_line(memory_store, order.id, material_id, ordered_mg=KG, actor=ACTOR)
    assert small.expected_unit_cost_cents_per_kg is None
    bulk = add_line(memory_store, order.id, material_id, ordered_mg=100 * KG, actor=ACTOR)
    assert bulk.expected_unit_cost_cents_per_kg == 80


def test_garbage_dates_refused(memory_store: Store) -> None:
    supplier_id, material_id = _supplier_and_material(memory_store)
    with pytest.raises(ValidationError):
        record_quote(
            memory_store,
            supplier_id,
            material_id,
            unit_cost_cents_per_kg=100,
            actor=ACTOR,
            quoted_on="banana",
        )
    with pytest.raises(ValidationError):
        create_purchase_order(memory_store, supplier_id, actor=ACTOR, expected_on="soon")


def test_expected_on_in_past_refused(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError

    supplier_id, _material_id = _supplier_and_material(memory_store)
    with pytest.raises(ValidationError, match="in the past"):
        create_purchase_order(memory_store, supplier_id, actor=ACTOR, expected_on="2020-01-01")
