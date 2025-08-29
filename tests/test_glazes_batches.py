import pytest

from kilnkeeper.batches import get_batch, ingredient_milligrams, list_batches, mix_batch
from kilnkeeper.errors import ConflictError, InsufficientStockError, ValidationError
from kilnkeeper.glazes import RecipeIngredient, create_recipe, get_recipe, revise_recipe
from kilnkeeper.materials import (
    create_material,
    record_purchase,
    retire_material,
    stock_balance_mg,
)
from kilnkeeper.store import Store

ACTOR = "glaze-tech"


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    ids: dict[str, int] = {}
    for name, grams, cost in (
        ("feldspar", 10_000, 2000),
        ("silica", 10_000, 1000),
        ("kaolin", 10_000, 1500),
        ("bentonite", 1_000, 300),
    ):
        material = create_material(memory_store, name=name, actor=ACTOR)
        record_purchase(
            memory_store,
            material.id,
            amount_mg=grams * 1000,
            total_cost_cents=cost,
            actor=ACTOR,
        )
        ids[name] = material.id
    recipe = create_recipe(
        memory_store,
        name="Studio White",
        ingredients=[
            RecipeIngredient(ids["feldspar"], "base", 5000),
            RecipeIngredient(ids["silica"], "base", 3000),
            RecipeIngredient(ids["kaolin"], "base", 2000),
            RecipeIngredient(ids["bentonite"], "addition", 200),
        ],
        actor=ACTOR,
    )
    ids["recipe"] = recipe.id
    return ids


def test_ingredient_milligrams_exact_with_additions(
    memory_store: Store, studio: dict[str, int]
) -> None:
    recipe = get_recipe(memory_store, studio["recipe"])
    amounts = ingredient_milligrams(recipe, 1_000_001)
    base_total = amounts[studio["feldspar"]] + amounts[studio["silica"]] + amounts[studio["kaolin"]]
    assert base_total == 1_000_001
    # 2% addition over-and-above: 20000.02 mg rounds half-up to 20000.
    assert amounts[studio["bentonite"]] == 20_000


def test_mix_batch_consumes_stock_and_costs(memory_store: Store, studio: dict[str, int]) -> None:
    batch = mix_batch(
        memory_store,
        studio["recipe"],
        dry_weight_mg=1_000_000,
        water_ml=800,
        initial_volume_ml=1500,
        actor=ACTOR,
        specific_gravity_milli=1450,
    )
    assert batch.remaining_volume_ml == 1500
    assert batch.status == "active"
    assert stock_balance_mg(memory_store, studio["feldspar"]) == 10_000_000 - 500_000
    assert stock_balance_mg(memory_store, studio["bentonite"]) == 1_000_000 - 20_000
    # Weighted-average values: feldspar 500g of 10kg@2000c = 100c,
    # silica 300g of 10kg@1000c = 30c, kaolin 200g of 10kg@1500c = 30c,
    # bentonite 20g of 1kg@300c = 6c.
    assert batch.cost_cents == 166
    assert get_batch(memory_store, batch.id) == batch
    assert [b.id for b in list_batches(memory_store, status="active")] == [batch.id]


def test_mix_short_ingredient_consumes_nothing(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(InsufficientStockError) as caught:
        mix_batch(
            memory_store,
            studio["recipe"],
            dry_weight_mg=100_000_000,
            water_ml=0,
            initial_volume_ml=1000,
            actor=ACTOR,
        )
    shortages = caught.value.details["shortages"]
    assert isinstance(shortages, list)
    assert {entry["material_id"] for entry in shortages} == {
        studio["feldspar"],
        studio["silica"],
        studio["kaolin"],
        studio["bentonite"],
    }
    assert stock_balance_mg(memory_store, studio["feldspar"]) == 10_000_000
    assert list_batches(memory_store) == []


def test_same_material_base_and_addition_combined(memory_store: Store) -> None:
    silica = create_material(memory_store, name="silica", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=2_000_000, total_cost_cents=100, actor=ACTOR)
    recipe = create_recipe(
        memory_store,
        name="Silica Plus",
        ingredients=[
            RecipeIngredient(silica.id, "base", 10000),
            RecipeIngredient(silica.id, "addition", 500),
        ],
        actor=ACTOR,
    )
    batch = mix_batch(
        memory_store,
        recipe.id,
        dry_weight_mg=1_000_000,
        water_ml=0,
        initial_volume_ml=900,
        actor=ACTOR,
    )
    assert stock_balance_mg(memory_store, silica.id) == 2_000_000 - 1_050_000
    assert batch.cost_cents == 53  # 1050g of 2000g @100c, half-up


def test_mix_validation(memory_store: Store, studio: dict[str, int]) -> None:
    for kwargs in (
        {"dry_weight_mg": 0, "water_ml": 0, "initial_volume_ml": 100},
        {"dry_weight_mg": 100, "water_ml": -1, "initial_volume_ml": 100},
        {"dry_weight_mg": 100, "water_ml": 0, "initial_volume_ml": 0},
        {
            "dry_weight_mg": 100,
            "water_ml": 0,
            "initial_volume_ml": 100,
            "specific_gravity_milli": 0,
        },
    ):
        with pytest.raises(ValidationError):
            mix_batch(memory_store, studio["recipe"], actor=ACTOR, **kwargs)  # type: ignore[arg-type]


def test_mix_superseded_and_retired_need_flags(memory_store: Store, studio: dict[str, int]) -> None:
    revise_recipe(
        memory_store,
        studio["recipe"],
        ingredients=[RecipeIngredient(studio["silica"], "base", 10000)],
        actor=ACTOR,
    )
    with pytest.raises(ConflictError):
        mix_batch(
            memory_store,
            studio["recipe"],
            dry_weight_mg=1000,
            water_ml=0,
            initial_volume_ml=100,
            actor=ACTOR,
        )
    batch = mix_batch(
        memory_store,
        studio["recipe"],
        dry_weight_mg=1000,
        water_ml=0,
        initial_volume_ml=100,
        actor=ACTOR,
        allow_superseded=True,
    )
    assert batch.recipe_id == studio["recipe"]
    retire_material(memory_store, studio["silica"], actor=ACTOR)
    latest = get_recipe(memory_store, studio["recipe"] + 1)
    with pytest.raises(ConflictError):
        mix_batch(
            memory_store,
            latest.id,
            dry_weight_mg=1000,
            water_ml=0,
            initial_volume_ml=100,
            actor=ACTOR,
        )
    mix_batch(
        memory_store,
        latest.id,
        dry_weight_mg=1000,
        water_ml=0,
        initial_volume_ml=100,
        actor=ACTOR,
        allow_retired_materials=True,
    )


def test_mix_tiny_batch_and_past_expiry_refused(
    memory_store: Store, studio: dict[str, int]
) -> None:
    with pytest.raises(ValidationError):
        mix_batch(
            memory_store,
            studio["recipe"],
            dry_weight_mg=10,
            water_ml=0,
            initial_volume_ml=100,
            actor=ACTOR,
        )
    from datetime import date, timedelta

    with pytest.raises(ValidationError):
        mix_batch(
            memory_store,
            studio["recipe"],
            dry_weight_mg=100_000,
            water_ml=0,
            initial_volume_ml=100,
            actor=ACTOR,
            expires_on=date.today() - timedelta(days=1),
        )


def test_mix_request_id_idempotent(memory_store: Store, studio: dict[str, int]) -> None:
    first = mix_batch(
        memory_store,
        studio["recipe"],
        dry_weight_mg=100_000,
        water_ml=0,
        initial_volume_ml=100,
        actor=ACTOR,
        request_id="mix-1",
    )
    again = mix_batch(
        memory_store,
        studio["recipe"],
        dry_weight_mg=100_000,
        water_ml=0,
        initial_volume_ml=100,
        actor=ACTOR,
        request_id="mix-1",
    )
    assert again.id == first.id
    with pytest.raises(ConflictError):
        mix_batch(
            memory_store,
            studio["recipe"],
            dry_weight_mg=200_000,
            water_ml=0,
            initial_volume_ml=100,
            actor=ACTOR,
            request_id="mix-1",
        )


def test_batch_ledger_guards(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.batch_ledger import (
        add_water,
        adjust_batch_volume,
        discard_batch,
        extend_batch_expiry,
        waste_batch_volume,
    )

    batch = mix_batch(
        memory_store,
        studio["recipe"],
        dry_weight_mg=1_000_000,
        water_ml=800,
        initial_volume_ml=1000,
        actor=ACTOR,
    )
    with pytest.raises(ValidationError, match="greater than zero"):
        add_water(memory_store, batch.id, volume_ml=0, actor=ACTOR)
    with pytest.raises(ValidationError, match="specific_gravity"):
        add_water(memory_store, batch.id, volume_ml=10, actor=ACTOR, specific_gravity_milli=0)
    with pytest.raises(ValidationError, match="must not be negative"):
        adjust_batch_volume(memory_store, batch.id, measured_ml=-1, note="x", actor=ACTOR)
    with pytest.raises(ValidationError, match="needs a note"):
        adjust_batch_volume(memory_store, batch.id, measured_ml=1, note=" ", actor=ACTOR)
    with pytest.raises(ValidationError, match="nothing to adjust"):
        adjust_batch_volume(
            memory_store,
            batch.id,
            measured_ml=batch.remaining_volume_ml,
            note="same",
            actor=ACTOR,
        )
    with pytest.raises(ValidationError, match="greater than zero"):
        waste_batch_volume(memory_store, batch.id, volume_ml=0, note="spill", actor=ACTOR)
    with pytest.raises(ValidationError, match="needs a note"):
        waste_batch_volume(memory_store, batch.id, volume_ml=1, note="", actor=ACTOR)
    discard_batch(memory_store, batch.id, actor=ACTOR, reason="contaminated")
    with pytest.raises(ConflictError, match="discarded"):
        add_water(memory_store, batch.id, volume_ml=10, actor=ACTOR)
    with pytest.raises(ConflictError, match="discarded"):
        adjust_batch_volume(memory_store, batch.id, measured_ml=1, note="x", actor=ACTOR)
    with pytest.raises(ConflictError):
        extend_batch_expiry(
            memory_store,
            batch.id,
            expires_on=__import__("datetime").date(2099, 1, 1),
            note="still good",
            actor=ACTOR,
        )
