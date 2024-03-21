from datetime import datetime, timezone

import pytest

from kilnkeeper.batches import mix_batch
from kilnkeeper.errors import NotFoundError
from kilnkeeper.glaze_reports import low_stock_report, piece_cost
from kilnkeeper.glazes import RecipeIngredient, create_recipe
from kilnkeeper.glazing import apply_glaze
from kilnkeeper.materials import (
    consume_material,
    create_material,
    record_purchase,
    retire_material,
)
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant

ACTOR = "glaze-tech"
NOW = datetime(2027, 6, 1, tzinfo=timezone.utc)


def test_piece_cost_glaze_only(memory_store: Store) -> None:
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
        charge_markup_percent=50,
    )
    batch = mix_batch(
        memory_store,
        recipe.id,
        dry_weight_mg=1_000_000,
        water_ml=0,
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
    apply_glaze(memory_store, piece_id=piece.id, batch_id=batch.id, volume_ml=100, actor=ACTOR)
    cost = piece_cost(memory_store, piece.id)
    assert cost.glaze_cost_cents == 20
    assert cost.glaze_charged_cents == 30
    assert cost.firing_gross_cents == 0
    assert cost.total_cost_cents == 20
    assert cost.total_charged_cents == 30
    with pytest.raises(NotFoundError):
        piece_cost(memory_store, 999)


def test_low_stock_report_days_of_cover(memory_store: Store) -> None:
    silica = create_material(
        memory_store, name="silica", actor=ACTOR, reorder_threshold_mg=1_000_000
    )
    record_purchase(memory_store, silica.id, amount_mg=2_000_000, total_cost_cents=100, actor=ACTOR)
    consume_material(memory_store, silica.id, amount_mg=1_200_000, actor=ACTOR)
    kaolin = create_material(memory_store, name="kaolin", actor=ACTOR, reorder_threshold_mg=500_000)
    record_purchase(memory_store, kaolin.id, amount_mg=400_000, total_cost_cents=50, actor=ACTOR)
    feldspar = create_material(
        memory_store, name="feldspar", actor=ACTOR, reorder_threshold_mg=100_000
    )
    record_purchase(
        memory_store, feldspar.id, amount_mg=5_000_000, total_cost_cents=50, actor=ACTOR
    )
    untracked = create_material(memory_store, name="ash", actor=ACTOR)
    retire_material(memory_store, untracked.id, actor=ACTOR)

    report = low_stock_report(memory_store, now=datetime.now(timezone.utc))
    assert [entry.name for entry in report] == ["silica", "kaolin"]
    silica_entry = report[0]
    assert silica_entry.balance_mg == 800_000
    assert silica_entry.consumed_90d_mg == 1_200_000
    assert silica_entry.days_of_cover == 60.0
    assert report[1].days_of_cover is None


def test_low_stock_window_excludes_old_consumption(memory_store: Store) -> None:
    silica = create_material(
        memory_store, name="silica", actor=ACTOR, reorder_threshold_mg=1_000_000
    )
    record_purchase(memory_store, silica.id, amount_mg=2_000_000, total_cost_cents=100, actor=ACTOR)
    # Seed a consumption movement 120 days before the report moment.
    with memory_store.transaction():
        memory_store.execute(
            "INSERT INTO stock_movements (material_id, kind, amount_mg, value_cents,"
            " created_by, created_at) VALUES (?, 'consume', -1500000, -75, ?, ?)",
            (silica.id, ACTOR, format_instant(datetime(2027, 2, 1, tzinfo=timezone.utc))),
        )
    report = low_stock_report(memory_store, now=NOW)
    assert len(report) == 1
    assert report[0].consumed_90d_mg == 0
    assert report[0].days_of_cover is None
