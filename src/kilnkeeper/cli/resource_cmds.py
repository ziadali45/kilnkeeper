"""Resource commands: add and list bookable studio resources."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.resources import KINDS, create_resource, list_resources
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    resource = sub.add_parser("resource", help="manage bookable resources")
    commands = resource.add_subparsers(dest="resource_command", required=True)

    add = commands.add_parser("add", help="add a resource")
    add.add_argument("--kind", required=True, choices=KINDS)
    add.add_argument("--name", required=True)
    add.add_argument("--capacity", type=int, default=1)
    add.add_argument("--max-temp-c", type=int)
    add.add_argument("--hourly-rate", default="0", help="decimal amount, e.g. 6.00")
    add.add_argument("--setup-minutes", type=int, default=0)
    add.add_argument("--cleanup-minutes", type=int, default=0)
    add_actor(add)

    listing = commands.add_parser("list", help="list resources")
    listing.add_argument("--kind", choices=KINDS)
    listing.add_argument("--status")
    add_page_args(listing)

    return {
        ("resource", "add"): _add,
        ("resource", "list"): _list,
    }


def _add(store: Store, args: argparse.Namespace) -> object:
    resource = create_resource(
        store,
        kind=args.kind,
        name=args.name,
        capacity=args.capacity,
        max_temp_c=args.max_temp_c,
        hourly_rate_cents=parse_cents(args.hourly_rate, field="hourly rate"),
        setup_minutes=args.setup_minutes,
        cleanup_minutes=args.cleanup_minutes,
        actor=args.actor,
    )
    return resource.to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    resources = list_resources(
        store, kind=args.kind, status=args.status, limit=args.limit, offset=args.offset
    )
    return [r.to_dict() for r in resources]
