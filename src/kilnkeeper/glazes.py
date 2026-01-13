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

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.glaze_model import BASE_TOTAL_BASIS_POINTS as BASE_TOTAL_BASIS_POINTS  # re-export
from kilnkeeper.glaze_model import CONES as CONES  # re-export
from kilnkeeper.glaze_model import INGREDIENT_ROLES as INGREDIENT_ROLES  # re-export
from kilnkeeper.glaze_model import (
    MAX_ADDITION_BASIS_POINTS as MAX_ADDITION_BASIS_POINTS,  # re-export
)
from kilnkeeper.glaze_model import MAX_MARKUP_PERCENT as MAX_MARKUP_PERCENT  # re-export
from kilnkeeper.glaze_model import SURFACES as SURFACES  # re-export
from kilnkeeper.glaze_model import GlazeRecipe as GlazeRecipe  # re-export
from kilnkeeper.glaze_model import RecipeIngredient as RecipeIngredient  # re-export
from kilnkeeper.glaze_model import _recipe_from_row
from kilnkeeper.glaze_model import get_recipe as get_recipe  # re-export
from kilnkeeper.materials import Material, get_material
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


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
