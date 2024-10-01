import pytest

from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    ValidationError,
)
from kilnkeeper.materials import (
    consume_material,
    create_material,
    list_materials,
    record_purchase,
    retire_material,
    stock_balance_mg,
    stock_movements,
    stock_value_cents,
)
from kilnkeeper.stock_adjustments import adjust_stock, return_stock, waste_stock
from kilnkeeper.store import Store

ACTOR = "studio-manager"


def test_create_material_lead_implies_food_safe_blocker(memory_store: Store) -> None:
    lead = create_material(memory_store, name="Lead carbonate", actor=ACTOR, hazard="lead")
    assert lead.food_safe_blocker is True
    silica = create_material(memory_store, name="Silica", actor=ACTOR, hazard="silica_dust")
    assert silica.food_safe_blocker is False
    with pytest.raises(ConflictError):
        create_material(memory_store, name="Silica", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_material(memory_store, name="X", actor=ACTOR, hazard="radioactive")
    assert [m.name for m in list_materials(memory_store)] == ["Lead carbonate", "Silica"]


def test_purchase_and_weighted_average_consumption(memory_store: Store) -> None:
    silica = create_material(memory_store, name="Silica", actor=ACTOR)
    record_purchase(
        memory_store, silica.id, amount_mg=10_000_000, total_cost_cents=1000, actor=ACTOR
    )
    record_purchase(
        memory_store, silica.id, amount_mg=10_000_000, total_cost_cents=3000, actor=ACTOR
    )
    assert stock_balance_mg(memory_store, silica.id) == 20_000_000
    assert stock_value_cents(memory_store, silica.id) == 4000
    movement = consume_material(memory_store, silica.id, amount_mg=5_000_000, actor=ACTOR)
    # Average cost is 4000c / 20kg; consuming 5kg takes exactly 1000c.
    assert movement.value_cents == -1000
    assert stock_balance_mg(memory_store, silica.id) == 15_000_000
    assert stock_value_cents(memory_store, silica.id) == 3000


def test_consumption_rounding_residue_stays_in_inventory(memory_store: Store) -> None:
    oxide = create_material(memory_store, name="Cobalt oxide", actor=ACTOR)
    record_purchase(memory_store, oxide.id, amount_mg=3, total_cost_cents=10, actor=ACTOR)
    first = consume_material(memory_store, oxide.id, amount_mg=1, actor=ACTOR)
    assert first.value_cents == -3  # 10/3 = 3.33, half-up to 3
    second = consume_material(memory_store, oxide.id, amount_mg=1, actor=ACTOR)
    assert second.value_cents == -4  # remaining 7c over 2mg: 3.5 -> 4
    third = consume_material(memory_store, oxide.id, amount_mg=1, actor=ACTOR)
    assert third.value_cents == -3  # last milligram takes the residue
    assert stock_balance_mg(memory_store, oxide.id) == 0
    assert stock_value_cents(memory_store, oxide.id) == 0


def test_stock_never_goes_negative(memory_store: Store) -> None:
    kaolin = create_material(memory_store, name="Kaolin", actor=ACTOR)
    record_purchase(memory_store, kaolin.id, amount_mg=1000, total_cost_cents=50, actor=ACTOR)
    with pytest.raises(InsufficientStockError) as caught:
        consume_material(memory_store, kaolin.id, amount_mg=1001, actor=ACTOR)
    assert caught.value.details == {
        "material_id": kaolin.id,
        "available_mg": 1000,
        "requested_mg": 1001,
    }
    assert stock_balance_mg(memory_store, kaolin.id) == 1000
    assert len(stock_movements(memory_store, kaolin.id)) == 1


def test_sourced_consumption_idempotent(memory_store: Store) -> None:
    feldspar = create_material(memory_store, name="Feldspar", actor=ACTOR)
    record_purchase(memory_store, feldspar.id, amount_mg=5000, total_cost_cents=250, actor=ACTOR)
    first = consume_material(
        memory_store,
        feldspar.id,
        amount_mg=2000,
        actor=ACTOR,
        source_type="glaze_batch",
        source_id=9,
    )
    again = consume_material(
        memory_store,
        feldspar.id,
        amount_mg=2000,
        actor=ACTOR,
        source_type="glaze_batch",
        source_id=9,
    )
    assert again.id == first.id
    assert stock_balance_mg(memory_store, feldspar.id) == 3000
    with pytest.raises(ConflictError):
        consume_material(
            memory_store,
            feldspar.id,
            amount_mg=1000,
            actor=ACTOR,
            source_type="glaze_batch",
            source_id=9,
        )


def test_retired_material_cannot_be_purchased(memory_store: Store) -> None:
    material = create_material(memory_store, name="Old stock", actor=ACTOR)
    retire_material(memory_store, material.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        record_purchase(memory_store, material.id, amount_mg=100, total_cost_cents=10, actor=ACTOR)
    with pytest.raises(ValidationError):
        record_purchase(memory_store, material.id, amount_mg=0, total_cost_cents=10, actor=ACTOR)


def test_adjust_and_waste_require_notes_and_stay_non_negative(memory_store: Store) -> None:
    silica = create_material(memory_store, name="Silica", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=10_000, total_cost_cents=100, actor=ACTOR)
    with pytest.raises(ValidationError):
        adjust_stock(memory_store, silica.id, amount_mg=-500, note=" ", actor=ACTOR)
    with pytest.raises(ValidationError):
        waste_stock(memory_store, silica.id, amount_mg=500, note="", actor=ACTOR)
    movement = adjust_stock(memory_store, silica.id, amount_mg=-1000, note="stocktake", actor=ACTOR)
    assert movement.value_cents == -10
    assert stock_balance_mg(memory_store, silica.id) == 9000
    assert stock_value_cents(memory_store, silica.id) == 90
    wasted = waste_stock(memory_store, silica.id, amount_mg=9000, note="spilled", actor=ACTOR)
    assert wasted.value_cents == -90
    assert stock_balance_mg(memory_store, silica.id) == 0
    assert stock_value_cents(memory_store, silica.id) == 0
    with pytest.raises(InsufficientStockError):
        adjust_stock(memory_store, silica.id, amount_mg=-1, note="stocktake", actor=ACTOR)
    # Found stock with no cost basis enters at zero value.
    adjust_stock(memory_store, silica.id, amount_mg=500, note="found a bag", actor=ACTOR)
    assert stock_balance_mg(memory_store, silica.id) == 500
    assert stock_value_cents(memory_store, silica.id) == 0


def test_return_stock_valued_at_average_cost(memory_store: Store) -> None:
    silica = create_material(memory_store, name="Silica", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=10_000, total_cost_cents=100, actor=ACTOR)
    consume_material(memory_store, silica.id, amount_mg=4000, actor=ACTOR)
    movement = return_stock(
        memory_store, silica.id, amount_mg=1000, note="unused dry mix", actor=ACTOR
    )
    assert movement.kind == "return"
    assert movement.value_cents == 10
    assert stock_balance_mg(memory_store, silica.id) == 7000
    assert stock_value_cents(memory_store, silica.id) == 70
    with pytest.raises(ValidationError):
        return_stock(memory_store, silica.id, amount_mg=100, note=" ", actor=ACTOR)


def test_return_stock_capped_at_prior_consumption(memory_store: Store) -> None:
    silica = create_material(memory_store, name="Silica", actor=ACTOR)
    # Nothing consumed yet: a return would create inventory from nothing.
    with pytest.raises(ConflictError) as caught:
        return_stock(memory_store, silica.id, amount_mg=5_000_000, note="found", actor=ACTOR)
    assert caught.value.details["returnable_mg"] == 0
    record_purchase(memory_store, silica.id, amount_mg=10_000, total_cost_cents=100, actor=ACTOR)
    consume_material(memory_store, silica.id, amount_mg=4000, actor=ACTOR)
    return_stock(memory_store, silica.id, amount_mg=3000, note="unused", actor=ACTOR)
    # 4000 consumed, 3000 already back: only 1000 more may return.
    with pytest.raises(ConflictError):
        return_stock(memory_store, silica.id, amount_mg=1001, note="more", actor=ACTOR)
    return_stock(memory_store, silica.id, amount_mg=1000, note="rest", actor=ACTOR)
    assert stock_balance_mg(memory_store, silica.id) == 10_000
    assert stock_value_cents(memory_store, silica.id) == 100


def test_positive_adjustment_invents_no_value(memory_store: Store) -> None:
    silica = create_material(memory_store, name="Silica", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=10_000, total_cost_cents=1000, actor=ACTOR)
    movement = adjust_stock(
        memory_store, silica.id, amount_mg=6000, note="stocktake found a bag", actor=ACTOR
    )
    assert movement.value_cents == 0
    assert stock_balance_mg(memory_store, silica.id) == 16_000
    assert stock_value_cents(memory_store, silica.id) == 1000


def test_stock_balance_unknown_material_errors(memory_store: Store) -> None:
    with pytest.raises(NotFoundError):
        stock_balance_mg(memory_store, 999)
    with pytest.raises(NotFoundError):
        stock_value_cents(memory_store, 999)
