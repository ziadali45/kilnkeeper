"""Glaze recipes: exact formulas, versioned instead of edited.

Percentages are basis points (10000 = 100.00%) so a recipe is exact
integer arithmetic, never floats. Base ingredients must sum to exactly
10000; additions (bentonite, colorants) are over-and-above, the way
studio recipes are actually written, with a sanity cap so a typo cannot
turn a 2% addition into a second base. A recipe is never edited in
place: revising creates the next version and old batches keep pointing
at the version they were mixed from. Nothing here is deleted.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.materials import Material, get_material
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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


def _validate_ingredients(
    store: Store, ingredients: list[RecipeIngredient], *, food_safe: bool
) -> None:
    if not ingredients:
        raise ValidationError("a recipe needs at least one base ingredient")
    seen: set[tuple[int, str]] = set()
    base_total = 0
    addition_total = 0
    blockers: list[str] = []
    for ingredient in ingredients:
        if ingredient.role not in INGREDIENT_ROLES:
            raise ValidationError(
                f"ingredient role must be one of {INGREDIENT_ROLES}, got {ingredient.role!r}"
            )
        if ingredient.basis_points <= 0:
            raise ValidationError("ingredient basis_points must be greater than zero")
        key = (ingredient.material_id, ingredient.role)
        if key in seen:
            raise ValidationError(
                f"material {ingredient.material_id} appears twice as {ingredient.role}",
                details={"material_id": ingredient.material_id, "role": ingredient.role},
            )
        seen.add(key)
        material: Material = get_material(store, ingredient.material_id)
        if material.status != "active":
            raise ConflictError(
                f"material {material.name!r} is retired and cannot join a new recipe",
                details={"material_id": material.id},
            )
        if material.food_safe_blocker:
            blockers.append(material.name)
        if ingredient.role == "base":
            base_total += ingredient.basis_points
        else:
            addition_total += ingredient.basis_points
    if base_total != BASE_TOTAL_BASIS_POINTS:
        raise ValidationError(
            f"base ingredients must sum to exactly {BASE_TOTAL_BASIS_POINTS} basis points,"
            f" got {base_total}",
            details={"base_basis_points": base_total},
        )
    if addition_total > MAX_ADDITION_BASIS_POINTS:
        raise ValidationError(
            f"additions total {addition_total} basis points, over the"
            f" {MAX_ADDITION_BASIS_POINTS} sanity cap",
            details={"addition_basis_points": addition_total},
        )
    if food_safe and blockers:
        raise ConflictError(
            "a food-safe recipe cannot contain food-safe blocker materials:"
            f" {', '.join(sorted(blockers))}",
            details={"blocker_materials": sorted(blockers)},
        )


def _validate_metadata(
    surface: str, charge_markup_percent: int, cone_min: str = "", cone_max: str = ""
) -> None:
    if surface not in SURFACES:
        raise ValidationError(f"surface must be one of {SURFACES}, got {surface!r}")
    if not 0 <= charge_markup_percent <= MAX_MARKUP_PERCENT:
        raise ValidationError(f"charge_markup_percent must be between 0 and {MAX_MARKUP_PERCENT}")
    for field, cone in (("cone_min", cone_min.strip()), ("cone_max", cone_max.strip())):
        if cone and cone not in CONES:
            raise ValidationError(f"{field} must be an Orton cone (022..14), got {cone!r}")
    if (
        cone_min.strip()
        and cone_max.strip()
        and CONES.index(cone_min.strip()) > CONES.index(cone_max.strip())
    ):
        raise ValidationError("cone_min must not be hotter than cone_max")


def _insert_recipe(
    store: Store,
    *,
    name: str,
    version: int,
    supersedes_id: int | None,
    ingredients: list[RecipeIngredient],
    cone_min: str,
    cone_max: str,
    surface: str,
    food_safe: bool,
    charge_markup_percent: int,
    notes: str,
    actor: str,
) -> GlazeRecipe:
    cursor = store.execute(
        "INSERT INTO glaze_recipes (name, version, supersedes_id, cone_min, cone_max,"
        " surface, food_safe, charge_markup_percent, notes, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            name,
            version,
            supersedes_id,
            cone_min.strip(),
            cone_max.strip(),
            surface,
            int(food_safe),
            charge_markup_percent,
            notes.strip(),
            actor,
            format_instant(now_utc()),
        ),
    )
    recipe_id = int(cursor.lastrowid or 0)
    for ingredient in ingredients:
        store.execute(
            "INSERT INTO glaze_recipe_ingredients"
            " (recipe_id, material_id, role, basis_points) VALUES (?, ?, ?, ?)",
            (recipe_id, ingredient.material_id, ingredient.role, ingredient.basis_points),
        )
    store.audit(
        actor=actor,
        action="glaze.recipe_created" if supersedes_id is None else "glaze.recipe_revised",
        entity="glaze_recipe",
        entity_id=recipe_id,
        detail={"name": name, "version": version, "supersedes_id": supersedes_id},
    )
    return get_recipe(store, recipe_id)


def create_recipe(
    store: Store,
    *,
    name: str,
    ingredients: list[RecipeIngredient],
    actor: str,
    cone_min: str = "",
    cone_max: str = "",
    surface: str = "",
    food_safe: bool = False,
    charge_markup_percent: int = 0,
    notes: str = "",
) -> GlazeRecipe:
    actor = require_actor(actor)
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError("recipe name must not be blank")
    _validate_metadata(surface, charge_markup_percent, cone_min, cone_max)
    with store.transaction():
        clash = store.one(
            "SELECT id, version FROM glaze_recipes WHERE name = ? COLLATE NOCASE"
            " ORDER BY version DESC LIMIT 1",
            (cleaned,),
        )
        if clash is not None:
            raise ConflictError(
                f"a glaze recipe named {cleaned!r} already exists; revise it instead",
                details={"recipe_id": int(clash["id"]), "version": int(clash["version"])},
            )
        _validate_ingredients(store, ingredients, food_safe=food_safe)
        return _insert_recipe(
            store,
            name=cleaned,
            version=1,
            supersedes_id=None,
            ingredients=ingredients,
            cone_min=cone_min,
            cone_max=cone_max,
            surface=surface,
            food_safe=food_safe,
            charge_markup_percent=charge_markup_percent,
            notes=notes,
            actor=actor,
        )


def revise_recipe(
    store: Store,
    recipe_id: int,
    *,
    ingredients: list[RecipeIngredient],
    actor: str,
    cone_min: str | None = None,
    cone_max: str | None = None,
    surface: str | None = None,
    food_safe: bool | None = None,
    charge_markup_percent: int | None = None,
    notes: str | None = None,
) -> GlazeRecipe:
    """Create the next version of a recipe; the old version is untouched."""
    actor = require_actor(actor)
    with store.transaction():
        current = get_recipe(store, recipe_id)
        latest = store.one(
            "SELECT MAX(version) AS v FROM glaze_recipes WHERE name = ?", (current.name,)
        )
        if latest is None or int(latest["v"]) != current.version:
            raise ConflictError(
                f"recipe {recipe_id} is version {current.version}, not the latest;"
                " revise the latest version",
                details={"recipe_id": recipe_id, "version": current.version},
            )
        new_surface = current.surface if surface is None else surface
        new_markup = (
            current.charge_markup_percent
            if charge_markup_percent is None
            else charge_markup_percent
        )
        new_food_safe = current.food_safe if food_safe is None else food_safe
        _validate_metadata(
            new_surface,
            new_markup,
            current.cone_min if cone_min is None else cone_min,
            current.cone_max if cone_max is None else cone_max,
        )
        _validate_ingredients(store, ingredients, food_safe=new_food_safe)
        return _insert_recipe(
            store,
            name=current.name,
            version=current.version + 1,
            supersedes_id=current.id,
            ingredients=ingredients,
            cone_min=current.cone_min if cone_min is None else cone_min,
            cone_max=current.cone_max if cone_max is None else cone_max,
            surface=new_surface,
            food_safe=new_food_safe,
            charge_markup_percent=new_markup,
            notes=current.notes if notes is None else notes,
            actor=actor,
        )


def list_recipes(
    store: Store,
    *,
    name: str | None = None,
    latest_only: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[GlazeRecipe]:
    builder = ClauseBuilder().eq("name", " ".join(name.split()) if name is not None else None)
    if latest_only:
        builder.raw(
            "version = (SELECT MAX(version) FROM glaze_recipes newer"
            " WHERE newer.name = glaze_recipes.name)"
        )
    page, page_params = page_clause(limit, offset)
    sql = (
        f"SELECT * FROM glaze_recipes{builder.where()} ORDER BY name COLLATE NOCASE, version{page}"
    )
    rows = store.all(sql, [*builder.params, *page_params])
    if not rows:
        return []
    ids = [int(row["id"]) for row in rows]
    placeholders = ", ".join("?" for _ in ids)
    ingredient_rows = store.all(
        f"SELECT * FROM glaze_recipe_ingredients WHERE recipe_id IN ({placeholders})"
        " ORDER BY recipe_id, role, basis_points DESC, id",
        tuple(ids),
    )
    by_recipe: dict[int, list[RecipeIngredient]] = {recipe_id: [] for recipe_id in ids}
    for ingredient_row in ingredient_rows:
        by_recipe[int(ingredient_row["recipe_id"])].append(
            RecipeIngredient(
                material_id=int(ingredient_row["material_id"]),
                role=str(ingredient_row["role"]),
                basis_points=int(ingredient_row["basis_points"]),
            )
        )
    return [_recipe_from_row(store, row, tuple(by_recipe[int(row["id"])])) for row in rows]
