from datetime import date

import pytest

from kilnkeeper.batch_ledger import add_water
from kilnkeeper.batches import get_batch, mix_batch
from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.errors import ConflictError, InsufficientStockError, StateTransitionError
from kilnkeeper.glazes import RecipeIngredient, create_recipe
from kilnkeeper.glazing import apply_glaze, list_applications, void_application
from kilnkeeper.materials import create_material, record_purchase
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, get_piece, transition_piece
from kilnkeeper.store import Store

ACTOR = "glaze-tech"


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    silica = create_material(memory_store, name="silica", actor=ACTOR)
    record_purchase(
        memory_store, silica.id, amount_mg=5_000_000, total_cost_cents=1500, actor=ACTOR
    )
    recipe = create_recipe(
        memory_store,
        name="Clear",
        ingredients=[RecipeIngredient(silica.id, "base", 10000)],
        actor=ACTOR,
        charge_markup_percent=100,
    )
    batch = mix_batch(
        memory_store,
        recipe.id,
        dry_weight_mg=1_000_000,
        water_ml=800,
        initial_volume_ml=1500,
        actor=ACTOR,
    )
    piece = create_piece(
        memory_store,
        member_id=member.id,
        title="Mug",
        clay_body="stoneware",
        weight_grams=400,
        actor=ACTOR,
    )
    for state in ("drying", "trimmed", "bisque_queued", "bisque_fired"):
        transition_piece(memory_store, piece.id, state, actor=ACTOR)
    return {"member": member.id, "batch": batch.id, "piece": piece.id, "recipe": recipe.id}


def test_apply_glaze_transitions_and_charges_markup(
    memory_store: Store, studio: dict[str, int]
) -> None:
    # Batch cost: 1kg of 5kg @1500c = 300c over 1500 ml.
    application = apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=studio["batch"], volume_ml=100, actor=ACTOR
    )
    assert application.cost_cents == 20
    assert get_piece(memory_store, studio["piece"]).state == "glazing"
    assert get_batch(memory_store, studio["batch"]).remaining_volume_ml == 1400
    charges = list_charges(memory_store, member_id=studio["member"])
    assert [(c.kind, c.amount_cents) for c in charges] == [("glaze", 40)]
    assert member_balance_cents(memory_store, studio["member"]) == 40


def test_layering_second_batch(memory_store: Store, studio: dict[str, int]) -> None:
    apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=studio["batch"], volume_ml=80, actor=ACTOR
    )
    second = apply_glaze(
        memory_store,
        piece_id=studio["piece"],
        batch_id=studio["batch"],
        volume_ml=40,
        coats=2,
        method="brush",
        actor=ACTOR,
    )
    assert second.coats == 2
    assert len(list_applications(memory_store, piece_id=studio["piece"])) == 2
    assert get_batch(memory_store, studio["batch"]).remaining_volume_ml == 1380


def test_apply_refused_for_wrong_state_and_short_volume(
    memory_store: Store, studio: dict[str, int]
) -> None:
    green = create_piece(
        memory_store,
        member_id=studio["member"],
        title="Bowl",
        clay_body="stoneware",
        weight_grams=300,
        actor=ACTOR,
    )
    with pytest.raises(StateTransitionError):
        apply_glaze(
            memory_store, piece_id=green.id, batch_id=studio["batch"], volume_ml=10, actor=ACTOR
        )
    with pytest.raises(InsufficientStockError):
        apply_glaze(
            memory_store,
            piece_id=studio["piece"],
            batch_id=studio["batch"],
            volume_ml=1501,
            actor=ACTOR,
        )


def test_expired_batch_refused(memory_store: Store, studio: dict[str, int]) -> None:
    silica = create_material(memory_store, name="kaolin", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=2_000_000, total_cost_cents=100, actor=ACTOR)
    recipe = create_recipe(
        memory_store,
        name="Old Matte",
        ingredients=[RecipeIngredient(silica.id, "base", 10000)],
        actor=ACTOR,
    )
    batch = mix_batch(
        memory_store,
        recipe.id,
        dry_weight_mg=500_000,
        water_ml=0,
        initial_volume_ml=700,
        actor=ACTOR,
        expires_on=date(2020, 1, 31),
        today=date(2020, 1, 1),
    )
    with pytest.raises(ConflictError):
        apply_glaze(
            memory_store,
            piece_id=studio["piece"],
            batch_id=batch.id,
            volume_ml=10,
            actor=ACTOR,
        )


def test_void_application_voids_charge_not_volume(
    memory_store: Store, studio: dict[str, int]
) -> None:
    application = apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=studio["batch"], volume_ml=100, actor=ACTOR
    )
    voided = void_application(memory_store, application.id, actor=ACTOR, reason="wrong piece")
    assert voided.is_voided
    assert member_balance_cents(memory_store, studio["member"]) == 0
    assert get_batch(memory_store, studio["batch"]).remaining_volume_ml == 1400
    assert list_applications(memory_store, piece_id=studio["piece"]) == []
    assert len(list_applications(memory_store, piece_id=studio["piece"], include_voided=True)) == 1
    with pytest.raises(ConflictError):
        void_application(memory_store, application.id, actor=ACTOR, reason="again")


def test_void_refused_after_queueing(memory_store: Store, studio: dict[str, int]) -> None:
    application = apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=studio["batch"], volume_ml=50, actor=ACTOR
    )
    transition_piece(memory_store, studio["piece"], "glaze_queued", actor=ACTOR)
    with pytest.raises(StateTransitionError):
        void_application(memory_store, application.id, actor=ACTOR, reason="too late")


def test_markup_zero_tracks_cost_only(memory_store: Store, studio: dict[str, int]) -> None:
    silica = create_material(memory_store, name="feldspar", actor=ACTOR)
    record_purchase(memory_store, silica.id, amount_mg=2_000_000, total_cost_cents=100, actor=ACTOR)
    recipe = create_recipe(
        memory_store,
        name="Free Glaze",
        ingredients=[RecipeIngredient(silica.id, "base", 10000)],
        actor=ACTOR,
    )
    batch = mix_batch(
        memory_store,
        recipe.id,
        dry_weight_mg=500_000,
        water_ml=0,
        initial_volume_ml=700,
        actor=ACTOR,
    )
    application = apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=batch.id, volume_ml=70, actor=ACTOR
    )
    assert application.cost_cents == 3  # 25c batch, 70/700 ml, half-up
    assert list_charges(memory_store, member_id=studio["member"]) == []


def _batch_costing(
    store: Store, *, name: str, cost_cents: int, volume_ml: int, markup: int = 100
) -> int:
    material = create_material(store, name=name, actor=ACTOR)
    record_purchase(
        store, material.id, amount_mg=1_000_000, total_cost_cents=cost_cents, actor=ACTOR
    )
    recipe = create_recipe(
        store,
        name=name,
        ingredients=[RecipeIngredient(material.id, "base", 10000)],
        actor=ACTOR,
        charge_markup_percent=markup,
    )
    batch = mix_batch(
        store,
        recipe.id,
        dry_weight_mg=1_000_000,
        water_ml=0,
        initial_volume_ml=volume_ml,
        actor=ACTOR,
    )
    assert batch.cost_cents == cost_cents
    return batch.id


def test_water_top_up_dilutes_cost_not_mints_it(
    memory_store: Store, studio: dict[str, int]
) -> None:
    batch_id = _batch_costing(memory_store, name="Diluted", cost_cents=100, volume_ml=100)
    add_water(memory_store, batch_id, volume_ml=100, actor=ACTOR)
    application = apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=batch_id, volume_ml=200, actor=ACTOR
    )
    assert application.cost_cents == 100
    assert member_balance_cents(memory_store, studio["member"]) == 200


def test_tiny_applications_sum_to_true_cost(memory_store: Store, studio: dict[str, int]) -> None:
    batch_id = _batch_costing(memory_store, name="Thin", cost_cents=100, volume_ml=1000)
    total_cost = 0
    for _ in range(100):
        total_cost += apply_glaze(
            memory_store, piece_id=studio["piece"], batch_id=batch_id, volume_ml=1, actor=ACTOR
        ).cost_cents
    assert total_cost == 10
    assert member_balance_cents(memory_store, studio["member"]) == 20


def test_void_last_application_returns_piece_to_bisque(
    memory_store: Store, studio: dict[str, int]
) -> None:
    application = apply_glaze(
        memory_store, piece_id=studio["piece"], batch_id=studio["batch"], volume_ml=50, actor=ACTOR
    )
    assert get_piece(memory_store, studio["piece"]).state == "glazing"
    void_application(memory_store, application.id, actor=ACTOR, reason="wrong bucket")
    assert get_piece(memory_store, studio["piece"]).state == "bisque_fired"


def test_apply_request_id_idempotent(memory_store: Store, studio: dict[str, int]) -> None:
    first = apply_glaze(
        memory_store,
        piece_id=studio["piece"],
        batch_id=studio["batch"],
        volume_ml=50,
        actor=ACTOR,
        request_id="apply-1",
    )
    again = apply_glaze(
        memory_store,
        piece_id=studio["piece"],
        batch_id=studio["batch"],
        volume_ml=50,
        actor=ACTOR,
        request_id="apply-1",
    )
    assert again.id == first.id
    assert get_batch(memory_store, studio["batch"]).remaining_volume_ml == 1450
    with pytest.raises(ConflictError):
        apply_glaze(
            memory_store,
            piece_id=studio["piece"],
            batch_id=studio["batch"],
            volume_ml=60,
            actor=ACTOR,
            request_id="apply-1",
        )


def test_toxic_material_blocks_food_safe_recipe(memory_store: Store) -> None:
    toxic = create_material(memory_store, name="manganese", hazard="toxic", actor=ACTOR)
    assert toxic.food_safe_blocker is True
    with pytest.raises(ConflictError):
        create_recipe(
            memory_store,
            name="Food Safe?",
            ingredients=[RecipeIngredient(toxic.id, "base", 10000)],
            actor=ACTOR,
            food_safe=True,
        )


def test_coats_cap(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.errors import ValidationError

    with pytest.raises(ValidationError, match="coats"):
        apply_glaze(
            memory_store,
            piece_id=studio["piece"],
            batch_id=studio["batch"],
            volume_ml=100,
            coats=100,
            actor=ACTOR,
        )
