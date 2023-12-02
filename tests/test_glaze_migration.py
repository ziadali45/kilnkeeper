"""Migration 10 adds materials, stock movements and glaze recipes."""

from kilnkeeper.schema import MIGRATIONS
from kilnkeeper.store import Store


def test_migration_10_tables_and_indexes(memory_store: Store) -> None:
    assert memory_store.schema_version() == len(MIGRATIONS)
    tables = {
        row["name"] for row in memory_store.all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"materials", "stock_movements", "glaze_recipes", "glaze_recipe_ingredients"} <= tables
    indexes = {
        row["name"] for row in memory_store.all("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert {
        "stock_movements_material_idx",
        "stock_movements_source_idx",
        "glaze_ingredients_recipe_idx",
    } <= indexes
