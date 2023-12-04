import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.glazes import (
    RecipeIngredient,
    create_recipe,
    get_recipe,
    list_recipes,
    revise_recipe,
)
from kilnkeeper.materials import create_material, retire_material
from kilnkeeper.store import Store

ACTOR = "glaze-tech"


@pytest.fixture()
def mats(memory_store: Store) -> dict[str, int]:
    return {
        name: create_material(memory_store, name=name, actor=ACTOR).id
        for name in ("silica", "kaolin", "feldspar", "bentonite")
    }


def base(mats: dict[str, int]) -> list[RecipeIngredient]:
    return [
        RecipeIngredient(mats["feldspar"], "base", 5000),
        RecipeIngredient(mats["silica"], "base", 3000),
        RecipeIngredient(mats["kaolin"], "base", 2000),
        RecipeIngredient(mats["bentonite"], "addition", 200),
    ]


def test_create_recipe_exact_basis_points(memory_store: Store, mats: dict[str, int]) -> None:
    recipe = create_recipe(
        memory_store,
        name="Studio White",
        ingredients=base(mats),
        actor=ACTOR,
        cone_min="5",
        cone_max="6",
        surface="gloss",
        food_safe=True,
    )
    assert recipe.version == 1
    assert recipe.base_basis_points == 10000
    assert recipe.addition_basis_points == 200
    assert get_recipe(memory_store, recipe.id).to_dict()["name"] == "Studio White"


def test_base_must_sum_to_exactly_10000(memory_store: Store, mats: dict[str, int]) -> None:
    short = [RecipeIngredient(mats["silica"], "base", 9999)]
    with pytest.raises(ValidationError) as caught:
        create_recipe(memory_store, name="Short", ingredients=short, actor=ACTOR)
    assert caught.value.details["base_basis_points"] == 9999
    with pytest.raises(ValidationError):
        create_recipe(memory_store, name="Empty", ingredients=[], actor=ACTOR)


def test_additions_cap_and_duplicates(memory_store: Store, mats: dict[str, int]) -> None:
    greedy = [*base(mats), RecipeIngredient(mats["kaolin"], "addition", 5001)]
    with pytest.raises(ValidationError):
        create_recipe(memory_store, name="Greedy", ingredients=greedy, actor=ACTOR)
    duplicate = [*base(mats), RecipeIngredient(mats["silica"], "base", 1)]
    with pytest.raises(ValidationError):
        create_recipe(memory_store, name="Dup", ingredients=duplicate, actor=ACTOR)
    # Same material as base and addition is a different role, allowed.
    both = [
        RecipeIngredient(mats["silica"], "base", 10000),
        RecipeIngredient(mats["silica"], "addition", 100),
    ]
    assert create_recipe(memory_store, name="Both", ingredients=both, actor=ACTOR).version == 1


def test_food_safe_blocker_refused(memory_store: Store, mats: dict[str, int]) -> None:
    lead = create_material(memory_store, name="lead frit", actor=ACTOR, hazard="lead")
    assert lead.food_safe_blocker
    ingredients = [RecipeIngredient(lead.id, "base", 10000)]
    with pytest.raises(ConflictError) as caught:
        create_recipe(
            memory_store, name="Shiny", ingredients=ingredients, actor=ACTOR, food_safe=True
        )
    assert caught.value.details["blocker_materials"] == ["lead frit"]
    # The same recipe without the food-safe claim is allowed.
    create_recipe(memory_store, name="Shiny", ingredients=ingredients, actor=ACTOR)


def test_retired_material_cannot_join_recipe(memory_store: Store, mats: dict[str, int]) -> None:
    retire_material(memory_store, mats["kaolin"], actor=ACTOR)
    with pytest.raises(ConflictError):
        create_recipe(memory_store, name="Old", ingredients=base(mats), actor=ACTOR)


def test_duplicate_name_and_revision_versioning(memory_store: Store, mats: dict[str, int]) -> None:
    recipe = create_recipe(memory_store, name="Studio White", ingredients=base(mats), actor=ACTOR)
    with pytest.raises(ConflictError):
        create_recipe(memory_store, name="Studio White", ingredients=base(mats), actor=ACTOR)
    revised = revise_recipe(
        memory_store,
        recipe.id,
        ingredients=[
            RecipeIngredient(mats["feldspar"], "base", 4500),
            RecipeIngredient(mats["silica"], "base", 3500),
            RecipeIngredient(mats["kaolin"], "base", 2000),
        ],
        actor=ACTOR,
        surface="satin",
    )
    assert revised.version == 2
    assert revised.supersedes_id == recipe.id
    assert revised.surface == "satin"
    # Old version untouched; revising a stale version is refused.
    assert get_recipe(memory_store, recipe.id).addition_basis_points == 200
    with pytest.raises(ConflictError):
        revise_recipe(memory_store, recipe.id, ingredients=base(mats), actor=ACTOR)
    assert [r.version for r in list_recipes(memory_store, name="Studio White")] == [1, 2]
    assert [r.version for r in list_recipes(memory_store, latest_only=True)] == [2]


def test_recipe_validation_and_missing(memory_store: Store, mats: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        create_recipe(
            memory_store, name="X", ingredients=base(mats), actor=ACTOR, surface="sparkly"
        )
    with pytest.raises(ValidationError):
        create_recipe(
            memory_store, name="X", ingredients=base(mats), actor=ACTOR, charge_markup_percent=-1
        )
    with pytest.raises(NotFoundError):
        get_recipe(memory_store, 999)
    with pytest.raises(NotFoundError):
        create_recipe(
            memory_store,
            name="Ghost",
            ingredients=[RecipeIngredient(999, "base", 10000)],
            actor=ACTOR,
        )
