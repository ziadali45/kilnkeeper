from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.materials import (
    create_material,
    retire_material,
    stock_balance_mg,
    stock_value_cents,
)
from kilnkeeper.purchase_orders import (
    add_line,
    create_purchase_order,
    get_line,
    get_purchase_order,
    on_order_mg,
    order_totals,
    place_order,
)
from kilnkeeper.receiving import list_receipts, receive_goods
from kilnkeeper.store import Store
from kilnkeeper.suppliers import create_supplier, price_history, record_quote

ACTOR = "desk"
KG = 1_000_000


def _placed(store: Store, kg: int = 10) -> tuple[int, int, int]:
    supplier = create_supplier(store, name="Clay Works", actor=ACTOR)
    material = create_material(store, name="Stoneware clay", actor=ACTOR)
    order = create_purchase_order(store, supplier.id, actor=ACTOR)
    line = add_line(store, order.id, material.id, ordered_mg=kg * KG, actor=ACTOR)
    place_order(store, order.id, actor=ACTOR)
    return order.id, line.id, material.id


def test_partial_then_full_receipt(memory_store: Store) -> None:
    order_id, line_id, material_id = _placed(memory_store)
    receipt = receive_goods(memory_store, order_id, [(line_id, 4 * KG, 520)], actor=ACTOR)
    assert receipt.lines[0].stock_movement_id is not None
    assert get_purchase_order(memory_store, order_id).status == "partially_received"
    assert stock_balance_mg(memory_store, material_id) == 4 * KG
    assert stock_value_cents(memory_store, material_id) == 520
    assert get_line(memory_store, line_id).remaining_mg == 6 * KG
    receive_goods(memory_store, order_id, [(line_id, 6 * KG, 780)], actor=ACTOR)
    assert get_purchase_order(memory_store, order_id).status == "received"
    assert stock_balance_mg(memory_store, material_id) == 10 * KG
    assert len(list_receipts(memory_store, order_id)) == 2
    with pytest.raises(ConflictError):
        receive_goods(memory_store, order_id, [(line_id, KG, 100)], actor=ACTOR)


def test_over_receipt_refused_then_allowed_with_note(memory_store: Store) -> None:
    order_id, line_id, material_id = _placed(memory_store, kg=5)
    with pytest.raises(ConflictError):
        receive_goods(memory_store, order_id, [(line_id, 6 * KG, 600)], actor=ACTOR)
    assert stock_balance_mg(memory_store, material_id) == 0
    with pytest.raises(ValidationError):
        receive_goods(
            memory_store,
            order_id,
            [(line_id, 6 * KG, 600)],
            actor=ACTOR,
            allow_over_receipt=True,
        )
    receipt = receive_goods(
        memory_store,
        order_id,
        [(line_id, 6 * KG, 600)],
        actor=ACTOR,
        allow_over_receipt=True,
        note="supplier sent an extra bag",
    )
    assert receipt.lines[0].over_receipt is True
    assert get_purchase_order(memory_store, order_id).status == "received"


def test_receipt_request_id_replay(memory_store: Store) -> None:
    order_id, line_id, material_id = _placed(memory_store)
    first = receive_goods(
        memory_store,
        order_id,
        [(line_id, 4 * KG, 520)],
        actor=ACTOR,
        request_id="delivery-1",
    )
    replay = receive_goods(
        memory_store,
        order_id,
        [(line_id, 4 * KG, 520)],
        actor=ACTOR,
        request_id="delivery-1",
    )
    assert replay.id == first.id
    assert stock_balance_mg(memory_store, material_id) == 4 * KG
    with pytest.raises(ConflictError):
        receive_goods(
            memory_store,
            order_id,
            [(line_id, 5 * KG, 520)],
            actor=ACTOR,
            request_id="delivery-1",
        )


def test_receive_retired_material_and_validation(memory_store: Store) -> None:
    order_id, line_id, material_id = _placed(memory_store)
    retire_material(memory_store, material_id, actor=ACTOR)
    # The commitment predates retirement, so receiving still works.
    receive_goods(memory_store, order_id, [(line_id, KG, 100)], actor=ACTOR)
    assert stock_balance_mg(memory_store, material_id) == KG
    with pytest.raises(ValidationError):
        receive_goods(memory_store, order_id, [], actor=ACTOR)
    with pytest.raises(ValidationError):
        receive_goods(memory_store, order_id, [(line_id, KG, 1), (line_id, KG, 1)], actor=ACTOR)
    with pytest.raises(ValidationError):
        receive_goods(memory_store, order_id, [(line_id, 0, 0)], actor=ACTOR)


def test_order_totals_and_on_order(memory_store: Store) -> None:
    supplier = create_supplier(memory_store, name="Ash Supply", actor=ACTOR)
    material = create_material(memory_store, name="Wood ash", actor=ACTOR)
    record_quote(memory_store, supplier.id, material.id, unit_cost_cents_per_kg=100, actor=ACTOR)
    order = create_purchase_order(memory_store, supplier.id, actor=ACTOR)
    line = add_line(memory_store, order.id, material.id, ordered_mg=10 * KG, actor=ACTOR)
    place_order(memory_store, order.id, actor=ACTOR)
    assert on_order_mg(memory_store, material.id) == 10 * KG
    receive_goods(memory_store, order.id, [(line.id, 4 * KG, 440)], actor=ACTOR)
    totals = order_totals(memory_store, order.id)
    assert totals.expected_cents == 1000
    assert totals.received_cents == 440
    # Expected for 4 kg at 100/kg is 400; actual 440 is +40 variance.
    assert totals.variance_cents == 40
    assert totals.ordered_mg == 10 * KG
    assert totals.received_mg == 4 * KG
    assert on_order_mg(memory_store, material.id) == 6 * KG


def test_price_history(memory_store: Store) -> None:
    order_id, line_id, material_id = _placed(memory_store)
    supplier_row = memory_store.one(
        "SELECT supplier_id FROM purchase_orders WHERE id = ?", (order_id,)
    )
    assert supplier_row is not None
    supplier_id = int(supplier_row["supplier_id"])
    record_quote(
        memory_store,
        supplier_id,
        material_id,
        unit_cost_cents_per_kg=100,
        actor=ACTOR,
        quoted_on="2026-01-01",
    )
    record_quote(
        memory_store,
        supplier_id,
        material_id,
        unit_cost_cents_per_kg=110,
        actor=ACTOR,
        quoted_on="2026-02-01",
    )
    receive_goods(memory_store, order_id, [(line_id, 5 * KG, 600)], actor=ACTOR)
    history = price_history(memory_store, material_id)
    quotes = [point for point in history if point.kind == "quote"]
    assert [point.unit_cost_cents_per_kg for point in quotes] == [100, 110]
    assert quotes[1].change_bps == 1000
    actuals = [point for point in history if point.kind == "actual"]
    assert actuals[0].unit_cost_cents_per_kg == 120


def test_extreme_receipt_cost_needs_variance_flag(memory_store: Store) -> None:
    supplier = create_supplier(memory_store, name="Glaze Co", actor=ACTOR)
    material = create_material(memory_store, name="Frit", actor=ACTOR)
    order = create_purchase_order(memory_store, supplier.id, actor=ACTOR)
    line = add_line(
        memory_store,
        order.id,
        material.id,
        ordered_mg=KG,
        actor=ACTOR,
        expected_unit_cost_cents_per_kg=100,
    )
    place_order(memory_store, order.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        receive_goods(memory_store, order.id, [(line.id, KG, 999_999)], actor=ACTOR)
    assert stock_balance_mg(memory_store, material.id) == 0
    receive_goods(
        memory_store,
        order.id,
        [(line.id, KG, 999_999)],
        actor=ACTOR,
        allow_cost_variance=True,
        note="supplier invoice verified",
    )
    assert stock_value_cents(memory_store, material.id) == 999_999
