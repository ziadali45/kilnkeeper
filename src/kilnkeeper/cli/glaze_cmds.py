"""Material and glaze commands.

Weights are entered in grams and converted to exact milligrams;
fractional milligrams are refused, in the same spirit as fractional
cents. Money amounts go through the usual decimal parser.
"""

from __future__ import annotations

import argparse
import re
from decimal import Decimal, InvalidOperation

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor
from kilnkeeper.errors import ValidationError
from kilnkeeper.materials import (
    HAZARDS,
    MATERIAL_STATUSES,
    adjust_stock,
    create_material,
    get_material,
    list_materials,
    record_purchase,
    retire_material,
    stock_balance_mg,
    stock_movements,
    stock_value_cents,
    waste_stock,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store

_GRAMS_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def parse_grams_to_mg(raw: str, *, field: str = "grams") -> int:
    text = raw.strip()
    if not _GRAMS_RE.match(text):
        raise ValidationError(f"{field} must be a plain decimal weight, got {raw!r}")
    try:
        milligrams = Decimal(text) * 1000
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise ValidationError(f"{field} is not a valid weight: {raw!r}") from exc
    if milligrams != milligrams.to_integral_value():
        raise ValidationError(f"{field} must not contain fractional milligrams: {raw!r}")
    return int(milligrams)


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

    return {
        ("material", "add"): _add,
        ("material", "list"): _list,
        ("material", "purchase"): _purchase,
        ("material", "adjust"): _adjust,
        ("material", "waste"): _waste,
        ("material", "retire"): _retire,
        ("material", "stock"): _stock,
    }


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
    return [material.to_dict() for material in list_materials(store, status=args.status)]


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
        "movements": [movement.to_dict() for movement in stock_movements(store, material.id)],
    }
