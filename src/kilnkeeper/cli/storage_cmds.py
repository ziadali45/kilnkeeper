"""Storage commands: units, assignments, renewals, overdue."""

from __future__ import annotations

import argparse
from datetime import date

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.storage import create_unit, reprice_unit, set_unit_status
from kilnkeeper.storage_model import UNIT_KINDS, UNIT_STATUSES, get_unit, list_units
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_date


def _date(raw: str | None) -> date:
    return date.fromisoformat(parse_date(raw)) if raw else date.today()


def register(sub: SubParsers) -> HandlerMap:
    storage = sub.add_parser("storage", help="locker and shelf storage rentals")
    commands = storage.add_subparsers(dest="storage_command", required=True)
    add = commands.add_parser("unit-add", help="add a storage unit")
    add.add_argument("--code", required=True)
    add.add_argument("--kind", choices=UNIT_KINDS, required=True)
    add.add_argument("--monthly-fee", required=True)
    add.add_argument("--deposit", default="0")
    add.add_argument("--location", default="")
    add.add_argument("--size", default="")
    add.add_argument("--notes", default="")
    add_actor(add)
    listing = commands.add_parser("unit-list", help="list storage units")
    listing.add_argument("--kind", choices=UNIT_KINDS)
    listing.add_argument("--status", choices=UNIT_STATUSES)
    add_page_args(listing)
    show = commands.add_parser("unit-show", help="show one storage unit")
    show.add_argument("unit_id", type=int)
    status = commands.add_parser("unit-status", help="change a unit status")
    status.add_argument("unit_id", type=int)
    status.add_argument("--status", choices=UNIT_STATUSES, required=True)
    add_actor(status)
    reprice = commands.add_parser("unit-reprice", help="reprice future assignments")
    reprice.add_argument("unit_id", type=int)
    reprice.add_argument("--monthly-fee", required=True)
    reprice.add_argument("--deposit", required=True)
    add_actor(reprice)
    return {
        ("storage", "unit-add"): _unit_add,
        ("storage", "unit-list"): _unit_list,
        ("storage", "unit-show"): _unit_show,
        ("storage", "unit-status"): _unit_status,
        ("storage", "unit-reprice"): _unit_reprice,
    }


def _unit_add(store: Store, args: argparse.Namespace) -> object:
    return create_unit(
        store,
        code=args.code,
        kind=args.kind,
        monthly_fee_cents=parse_cents(args.monthly_fee, field="monthly-fee"),
        deposit_cents=parse_cents(args.deposit, field="deposit"),
        location=args.location,
        size_label=args.size,
        notes=args.notes,
        actor=args.actor,
    ).to_dict()


def _unit_list(store: Store, args: argparse.Namespace) -> object:
    return [
        unit.to_dict()
        for unit in list_units(
            store, kind=args.kind, status=args.status, limit=args.limit, offset=args.offset
        )
    ]


def _unit_show(store: Store, args: argparse.Namespace) -> object:
    return get_unit(store, args.unit_id).to_dict()


def _unit_status(store: Store, args: argparse.Namespace) -> object:
    return set_unit_status(store, args.unit_id, args.status, actor=args.actor).to_dict()


def _unit_reprice(store: Store, args: argparse.Namespace) -> object:
    return reprice_unit(
        store,
        args.unit_id,
        monthly_fee_cents=parse_cents(args.monthly_fee, field="monthly-fee"),
        deposit_cents=parse_cents(args.deposit, field="deposit"),
        actor=args.actor,
    ).to_dict()
