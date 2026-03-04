from datetime import date

import pytest

from kilnkeeper.batch_ledger import (
    add_water,
    adjust_batch_volume,
    discard_batch,
    extend_batch_expiry,
    waste_batch_volume,
)
from kilnkeeper.batches import batch_events, mix_batch
from kilnkeeper.errors import ConflictError, InsufficientStockError, ValidationError
from kilnkeeper.glazes import RecipeIngredient, create_recipe
from kilnkeeper.materials import create_material, record_purchase
from kilnkeeper.store import Store

ACTOR = "glaze-tech"


@pytest.fixture()
def batch_id(memory_store: Store) -> int:
    silica = create_material(memory_store, name="silica", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=5_000_000, total_cost_cents=500, actor=ACTOR)
    recipe = create_recipe(
        memory_store,
        name="Clear",
        ingredients=[RecipeIngredient(silica.id, "base", 10000)],
        actor=ACTOR,
    )
    batch = mix_batch(
        memory_store,
        recipe.id,
        dry_weight_mg=1_000_000,
        water_ml=800,
        initial_volume_ml=1500,
        actor=ACTOR,
        expires_on=date(2027, 1, 31),
    )
    return batch.id


def test_water_top_up_and_sg(memory_store: Store, batch_id: int) -> None:
    batch = add_water(
        memory_store, batch_id, volume_ml=200, actor=ACTOR, specific_gravity_milli=1420
    )
    assert batch.remaining_volume_ml == 1700
    assert batch.water_ml == 1000
    assert batch.specific_gravity_milli == 1420
    assert [event.kind for event in batch_events(memory_store, batch_id)] == ["water_added"]


def test_adjust_to_measured_volume(memory_store: Store, batch_id: int) -> None:
    batch = adjust_batch_volume(
        memory_store, batch_id, measured_ml=1350, note="evaporation check", actor=ACTOR
    )
    assert batch.remaining_volume_ml == 1350
    with pytest.raises(ValidationError):
        adjust_batch_volume(memory_store, batch_id, measured_ml=1350, note="same", actor=ACTOR)
    with pytest.raises(ValidationError):
        adjust_batch_volume(memory_store, batch_id, measured_ml=1300, note=" ", actor=ACTOR)


def test_waste_to_depleted_and_revive(memory_store: Store, batch_id: int) -> None:
    with pytest.raises(InsufficientStockError):
        waste_batch_volume(memory_store, batch_id, volume_ml=1501, note="spill", actor=ACTOR)
    batch = waste_batch_volume(memory_store, batch_id, volume_ml=1500, note="spill", actor=ACTOR)
    assert batch.remaining_volume_ml == 0
    assert batch.status == "depleted"
    revived = add_water(memory_store, batch_id, volume_ml=100, actor=ACTOR)
    assert revived.status == "active"
    assert revived.remaining_volume_ml == 100


def test_discard_writes_off_remainder(memory_store: Store, batch_id: int) -> None:
    batch = discard_batch(memory_store, batch_id, reason="contaminated", actor=ACTOR)
    assert batch.status == "discarded"
    assert batch.remaining_volume_ml == 0
    assert batch.discard_reason == "contaminated"
    with pytest.raises(ConflictError):
        discard_batch(memory_store, batch_id, reason="again", actor=ACTOR)
    with pytest.raises(ConflictError):
        add_water(memory_store, batch_id, volume_ml=10, actor=ACTOR)
    with pytest.raises(ValidationError):
        discard_batch(memory_store, batch_id, reason=" ", actor=ACTOR)


def test_extend_expiry_rules(memory_store: Store, batch_id: int) -> None:
    batch = extend_batch_expiry(
        memory_store, batch_id, expires_on=date(2027, 3, 31), note="still good", actor=ACTOR
    )
    assert batch.expires_on == "2027-03-31"
    assert batch.is_expired(date(2027, 4, 1))
    assert not batch.is_expired(date(2027, 3, 31))
    with pytest.raises(ValidationError):
        extend_batch_expiry(
            memory_store, batch_id, expires_on=date(2027, 3, 31), note="same", actor=ACTOR
        )


def test_discarded_batch_is_terminal(memory_store: Store, batch_id: int) -> None:
    discard_batch(memory_store, batch_id, reason="contaminated", actor=ACTOR)
    with pytest.raises(ConflictError, match="discarded"):
        add_water(memory_store, batch_id, volume_ml=100, actor=ACTOR)
    with pytest.raises(ConflictError, match="discarded"):
        adjust_batch_volume(memory_store, batch_id, measured_ml=100, actor=ACTOR, note="found")
