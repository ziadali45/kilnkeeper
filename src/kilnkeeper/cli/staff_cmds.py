"""Staff, shift and timesheet commands."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.staff import ROLES, STATUSES, add_staff, get_staff, list_staff, set_staff_status
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(_register_staff(sub))
    return handlers


def _register_staff(sub: SubParsers) -> HandlerMap:
    staff = sub.add_parser("staff", help="staff, shifts and timesheets")
    commands = staff.add_subparsers(dest="staff_command", required=True)

    add = commands.add_parser("add", help="add a staff member")
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=ROLES, required=True)
    add.add_argument("--hourly-rate", required=True, help="e.g. 20.00")
    add.add_argument("--member", type=int)
    add_actor(add)

    listing = commands.add_parser("list", help="list staff")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--role", choices=ROLES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one staff member")
    show.add_argument("staff_id", type=int)

    status = commands.add_parser("status", help="set staff status")
    status.add_argument("staff_id", type=int)
    status.add_argument("status", choices=STATUSES)
    add_actor(status)

    return {
        ("staff", "add"): _add,
        ("staff", "list"): _list,
        ("staff", "show"): _show,
        ("staff", "status"): _status,
    }


def _add(store: Store, args: argparse.Namespace) -> object:
    return add_staff(
        store,
        name=args.name,
        role=args.role,
        hourly_rate_cents=parse_cents(args.hourly_rate),
        actor=args.actor,
        member_id=args.member,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        person.to_dict()
        for person in list_staff(
            store, status=args.status, role=args.role, limit=args.limit, offset=args.offset
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_staff(store, args.staff_id).to_dict()


def _status(store: Store, args: argparse.Namespace) -> object:
    return set_staff_status(store, args.staff_id, args.status, actor=args.actor).to_dict()
