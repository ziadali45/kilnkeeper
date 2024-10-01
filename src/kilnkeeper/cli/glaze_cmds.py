"""Material and glaze commands.

Weights are entered in grams and converted to exact milligrams;
fractional milligrams are refused, in the same spirit as fractional
cents. Money amounts go through the usual decimal parser.
"""

from __future__ import annotations

import argparse

from kilnkeeper.cli import batch_cmds
from kilnkeeper.cli.common import (
    HandlerMap,
    SubParsers,
    add_actor,
    add_page_args,
    parse_grams_to_mg,
)
from kilnkeeper.errors import ValidationError
from kilnkeeper.glaze_reports import low_stock_report
from kilnkeeper.glazes import (
    SURFACES,
    RecipeIngredient,
    create_recipe,
    list_recipes,
    revise_recipe,
)
from kilnkeeper.materials import (
    HAZARDS,
    MATERIAL_STATUSES,
    create_material,
    get_material,
    list_materials,
    record_purchase,
    retire_material,
    stock_balance_mg,
    stock_movements,
    stock_value_cents,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.query import page_clause
from kilnkeeper.stock_adjustments import adjust_stock, waste_stock
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    material = sub.add_parser("material", help="glaze materials and stock")
    commands = material.add_subparsers(dest="material_command", required=True)

    add = commands.add_parser("add", help="add a material")
    add.add_argument("--name", required=True)
    add.add_argument("--reorder-grams", default="0")
    add.add_argument("--hazard", choices=HAZARDS, default="")
    add.add_argument("--food-safe-blocker", action="store_true")
    add_actor(add)

    listing = commands.add_parser("list", help="list materials")
    listing.add_argument("--status", choices=MATERIAL_STATUSES)
    listing.add_argument(
        "--low-stock", action="store_true", help="only materials at/below reorder threshold"
    )
    add_page_args(listing)

    purchase = commands.add_parser("purchase", help="record a stock purchase")
    purchase.add_argument("material_id", type=int)
    purchase.add_argument("--grams", required=True)
    purchase.add_argument("--cost", required=True, help="total decimal amount, e.g. 25.00")
    add_actor(purchase)

    adjust = commands.add_parser("adjust", help="signed stocktake correction")
    adjust.add_argument("material_id", type=int)
    adjust.add_argument("--grams", required=True, help="signed grams, e.g. -12.5")
    adjust.add_argument("--note", required=True)
    add_actor(adjust)

    waste = commands.add_parser("waste", help="write off spilled or contaminated stock")
    waste.add_argument("material_id", type=int)
    waste.add_argument("--grams", required=True)
    waste.add_argument("--note", required=True)
    add_actor(waste)

    retire = commands.add_parser("retire", help="retire a material")
    retire.add_argument("material_id", type=int)
    add_actor(retire)

    stock = commands.add_parser("stock", help="balance, value and movements for a material")
    stock.add_argument("material_id", type=int)
    add_page_args(stock)

    glaze = sub.add_parser("glaze", help="glaze recipes, batches and applications")
    glaze_commands = glaze.add_subparsers(dest="glaze_command", required=True)

    recipe_add = glaze_commands.add_parser("recipe-add", help="add a glaze recipe")
    recipe_add.add_argument("--name", required=True)
    _add_recipe_arguments(recipe_add)
    add_actor(recipe_add)

    recipe_revise = glaze_commands.add_parser(
        "recipe-revise", help="create the next version of a recipe"
    )
    recipe_revise.add_argument("recipe_id", type=int)
    _add_recipe_arguments(recipe_revise, revise=True)
    add_actor(recipe_revise)

    recipe_list = glaze_commands.add_parser("recipe-list", help="list glaze recipes")
    recipe_list.add_argument("--name")
    recipe_list.add_argument("--latest-only", action="store_true")
    add_page_args(recipe_list)

    handlers: HandlerMap = {
        ("material", "add"): _add,
        ("material", "list"): _list,
        ("material", "purchase"): _purchase,
        ("material", "adjust"): _adjust,
        ("material", "waste"): _waste,
        ("material", "retire"): _retire,
        ("material", "stock"): _stock,
        ("glaze", "recipe-add"): _recipe_add,
        ("glaze", "recipe-revise"): _recipe_revise,
        ("glaze", "recipe-list"): _recipe_list,
    }
    handlers.update(batch_cmds.register_into(glaze_commands))
    return handlers


def _add_recipe_arguments(parser: argparse.ArgumentParser, *, revise: bool = False) -> None:
    parser.add_argument(
        "--ingredient",
        action="append",
        required=True,
        help="MATERIAL_ID:BASIS_POINTS or MATERIAL_ID:BASIS_POINTS:addition",
    )
    # On revise, absent means inherit; an explicit empty value clears.
    default = None if revise else ""
    parser.add_argument("--cone-min", default=default)
    parser.add_argument("--cone-max", default=default)
    parser.add_argument("--surface", choices=SURFACES, default=default)
    parser.add_argument(
        "--food-safe",
        action=argparse.BooleanOptionalAction,
        default=None if revise else False,
    )
    parser.add_argument("--charge-markup-percent", type=int, default=None if revise else 0)
    parser.add_argument("--notes", default=default)


def parse_ingredient(raw: str) -> RecipeIngredient:
    parts = raw.split(":")
    if len(parts) not in (2, 3):
        raise ValidationError(
            f"ingredient must be MATERIAL_ID:BASIS_POINTS[:addition], got {raw!r}"
        )
    try:
        material_id = int(parts[0])
        basis_points = int(parts[1])
    except ValueError as exc:
        raise ValidationError(f"ingredient ids and basis points must be integers: {raw!r}") from exc
    role = "base"
    if len(parts) == 3:
        if parts[2] != "addition":
            raise ValidationError(f"ingredient role must be 'addition' when given: {raw!r}")
        role = "addition"
    return RecipeIngredient(material_id=material_id, role=role, basis_points=basis_points)


def _add(store: Store, args: argparse.Namespace) -> object:
    material = create_material(
        store,
        name=args.name,
        reorder_threshold_mg=parse_grams_to_mg(args.reorder_grams, field="reorder grams"),
        hazard=args.hazard,
        food_safe_blocker=args.food_safe_blocker,
        actor=args.actor,
    )
    return material.to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    if args.low_stock:
        entries = low_stock_report(store)
        page, (limit, offset) = page_clause(args.limit, args.offset)
        del page  # validation only; the report is already materialised
        return [entry.to_dict() for entry in entries[offset : offset + limit]]
    materials = list_materials(store, status=args.status, limit=args.limit, offset=args.offset)
    return [material.to_dict() for material in materials]


def _purchase(store: Store, args: argparse.Namespace) -> object:
    movement = record_purchase(
        store,
        args.material_id,
        amount_mg=parse_grams_to_mg(args.grams),
        total_cost_cents=parse_cents(args.cost, field="cost"),
        actor=args.actor,
    )
    return movement.to_dict()


def _adjust(store: Store, args: argparse.Namespace) -> object:
    movement = adjust_stock(
        store,
        args.material_id,
        amount_mg=parse_grams_to_mg(args.grams),
        note=args.note,
        actor=args.actor,
    )
    return movement.to_dict()


def _waste(store: Store, args: argparse.Namespace) -> object:
    movement = waste_stock(
        store,
        args.material_id,
        amount_mg=parse_grams_to_mg(args.grams),
        note=args.note,
        actor=args.actor,
    )
    return movement.to_dict()


def _retire(store: Store, args: argparse.Namespace) -> object:
    return retire_material(store, args.material_id, actor=args.actor).to_dict()


def _stock(store: Store, args: argparse.Namespace) -> object:
    material = get_material(store, args.material_id)
    return {
        "material": material.to_dict(),
        "balance_mg": stock_balance_mg(store, material.id),
        "value_cents": stock_value_cents(store, material.id),
        "movements": [
            movement.to_dict()
            for movement in stock_movements(
                store, material.id, limit=args.limit, offset=args.offset
            )
        ],
    }


def _recipe_add(store: Store, args: argparse.Namespace) -> object:
    recipe = create_recipe(
        store,
        name=args.name,
        ingredients=[parse_ingredient(raw) for raw in args.ingredient],
        actor=args.actor,
        cone_min=args.cone_min,
        cone_max=args.cone_max,
        surface=args.surface,
        food_safe=args.food_safe,
        charge_markup_percent=args.charge_markup_percent,
        notes=args.notes,
    )
    return recipe.to_dict()


def _recipe_revise(store: Store, args: argparse.Namespace) -> object:
    recipe = revise_recipe(
        store,
        args.recipe_id,
        ingredients=[parse_ingredient(raw) for raw in args.ingredient],
        actor=args.actor,
        cone_min=args.cone_min,
        cone_max=args.cone_max,
        surface=args.surface,
        food_safe=args.food_safe,
        charge_markup_percent=args.charge_markup_percent,
        notes=args.notes,
    )
    return recipe.to_dict()


def _recipe_list(store: Store, args: argparse.Namespace) -> object:
    recipes = list_recipes(
        store,
        name=args.name,
        latest_only=args.latest_only,
        limit=args.limit,
        offset=args.offset,
    )
    return [recipe.to_dict() for recipe in recipes]
