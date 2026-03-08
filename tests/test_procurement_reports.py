from __future__ import annotations

from datetime import timedelta

from kilnkeeper.doctor import run_doctor
from kilnkeeper.materials import create_material, record_purchase
from kilnkeeper.purchase_orders import (
    add_line,
    create_purchase_order,
    place_order,
)
from kilnkeeper.receiving import receive_goods
from kilnkeeper.reports.period import resolve_period
from kilnkeeper.reports.procurement import (
    open_orders_report,
    procurement_report,
    reorder_report,
)
from kilnkeeper.store import Store
from kilnkeeper.suppliers import create_supplier, record_quote
from kilnkeeper.timewin import now_utc

ACTOR = "desk"
KG = 1_000_000


def _setup(store: Store) -> tuple[int, int, int]:
    supplier = create_supplier(store, name="Clay Works", actor=ACTOR)
    material = create_material(
        store, name="Stoneware clay", actor=ACTOR, reorder_threshold_mg=20 * KG
    )
    record_quote(store, supplier.id, material.id, unit_cost_cents_per_kg=120, actor=ACTOR)
    order = create_purchase_order(store, supplier.id, actor=ACTOR)
    # Legacy overdue row: expected date long past (now refused at create).
    store.execute("UPDATE purchase_orders SET expected_on = '2020-01-01' WHERE id = ?", (order.id,))
    line = add_line(store, order.id, material.id, ordered_mg=25 * KG, actor=ACTOR)
    place_order(store, order.id, actor=ACTOR)
    return order.id, line.id, material.id


def test_procurement_and_open_orders(memory_store: Store) -> None:
    order_id, line_id, material_id = _setup(memory_store)
    receive_goods(memory_store, order_id, [(line_id, 10 * KG, 1300)], actor=ACTOR)
    record_purchase(memory_store, material_id, amount_mg=KG, total_cost_cents=150, actor=ACTOR)
    tomorrow = (now_utc() + timedelta(days=1)).date().isoformat()
    report = procurement_report(memory_store, resolve_period(to_raw=tomorrow))
    suppliers = report["suppliers"]
    assert isinstance(suppliers, list) and len(suppliers) == 1
    assert suppliers[0]["spend_cents"] == 1300
    assert suppliers[0]["expected_cents"] == 1200
    assert suppliers[0]["variance_cents"] == 100
    assert report["adhoc_purchases"] == {"purchases": 1, "spend_cents": 150}
    assert report["total_spend_cents"] == 1450
    open_report = open_orders_report(memory_store)
    orders = open_report["orders"]
    assert isinstance(orders, list) and len(orders) == 1
    assert orders[0]["overdue"] is True
    assert open_report["overdue_count"] == 1


def test_reorder_net_of_on_order(memory_store: Store) -> None:
    order_id, line_id, _material_id = _setup(memory_store)
    receive_goods(memory_store, order_id, [(line_id, 10 * KG, 1300)], actor=ACTOR)
    report = reorder_report(memory_store)
    materials = report["materials"]
    assert isinstance(materials, list) and len(materials) == 1
    entry = materials[0]
    assert entry["on_hand_mg"] == 10 * KG
    assert entry["on_order_mg"] == 15 * KG
    # 20 kg threshold - 10 on hand - 15 on order: no shortfall.
    assert entry["shortfall_mg"] == 0
    assert entry["suggested_supplier_name"] == "Clay Works"
    assert entry["suggested_unit_cost_cents_per_kg"] == 120


def test_doctor_purchase_order_checks(memory_store: Store) -> None:
    _setup(memory_store)
    report = run_doctor(memory_store, now=now_utc() + timedelta(days=1))
    checks = {check["name"]: check for check in report["checks"]}  # type: ignore[union-attr]
    assert checks["overdue_purchase_orders"]["status"] == "warn"
    assert checks["receipt_stock_links"]["status"] == "ok"
