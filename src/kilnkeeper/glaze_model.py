"""Glaze recipe record, cone scale and read queries.

Split from :mod:`kilnkeeper.glazes` (recipe creation and revision);
``glazes`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

SURFACES = ("", "gloss", "satin", "matte", "crystalline")
INGREDIENT_ROLES = ("base", "addition")
BASE_TOTAL_BASIS_POINTS = 10_000
MAX_ADDITION_BASIS_POINTS = 5_000
MAX_MARKUP_PERCENT = 1_000
# Orton cone scale, coolest to hottest.
CONES = (
    "022",
    "021",
    "020",
    "019",
    "018",
    "017",
    "016",
    "015",
    "014",
    "013",
    "012",
    "011",
    "010",
    "09",
    "08",
    "07",
    "06",
    "05",
    "04",
    "03",
    "02",
    "01",
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
    "9",
    "10",
    "11",
    "12",
    "13",
    "14",
)


@dataclass(frozen=True)
class RecipeIngredient:
    material_id: int
    role: str
    basis_points: int

    def to_dict(self) -> dict[str, object]:
        return {
            "material_id": self.material_id,
            "role": self.role,
            "basis_points": self.basis_points,
        }


@dataclass(frozen=True)
class GlazeRecipe:
    id: int
    name: str
    version: int
    supersedes_id: int | None
    cone_min: str
    cone_max: str
    surface: str
    food_safe: bool
    charge_markup_percent: int
    notes: str
    created_by: str
    ingredients: tuple[RecipeIngredient, ...]

    @property
    def base_basis_points(self) -> int:
        return sum(i.basis_points for i in self.ingredients if i.role == "base")

    @property
    def addition_basis_points(self) -> int:
        return sum(i.basis_points for i in self.ingredients if i.role == "addition")

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "supersedes_id": self.supersedes_id,
            "cone_min": self.cone_min,
            "cone_max": self.cone_max,
            "surface": self.surface,
            "food_safe": self.food_safe,
            "charge_markup_percent": self.charge_markup_percent,
            "notes": self.notes,
            "created_by": self.created_by,
            "ingredients": [ingredient.to_dict() for ingredient in self.ingredients],
        }


def _ingredients_of(store: Store, recipe_id: int) -> tuple[RecipeIngredient, ...]:
    rows = store.all(
        "SELECT * FROM glaze_recipe_ingredients WHERE recipe_id = ?"
        " ORDER BY role, basis_points DESC, id",
        (recipe_id,),
    )
    return tuple(
        RecipeIngredient(
            material_id=int(row["material_id"]),
            role=str(row["role"]),
            basis_points=int(row["basis_points"]),
        )
        for row in rows
    )


def _recipe_from_row(
    store: Store,
    row: sqlite3.Row,
    ingredients: tuple[RecipeIngredient, ...] | None = None,
) -> GlazeRecipe:
    recipe_id = int(row["id"])
    return GlazeRecipe(
        id=recipe_id,
        name=str(row["name"]),
        version=int(row["version"]),
        supersedes_id=row["supersedes_id"],
        cone_min=str(row["cone_min"]),
        cone_max=str(row["cone_max"]),
        surface=str(row["surface"]),
        food_safe=bool(row["food_safe"]),
        charge_markup_percent=int(row["charge_markup_percent"]),
        notes=str(row["notes"]),
        created_by=str(row["created_by"]),
        ingredients=ingredients if ingredients is not None else _ingredients_of(store, recipe_id),
    )


def get_recipe(store: Store, recipe_id: int) -> GlazeRecipe:
    return _recipe_from_row(store, get_or_404(store, "glaze recipe", recipe_id))
