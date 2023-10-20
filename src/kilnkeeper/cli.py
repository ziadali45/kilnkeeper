"""Command-line interface: parse, call the domain, format, set exit code.

The CLI is deliberately thin. Every rule lives in the domain modules; this
file only translates arguments into domain calls and domain results (or
typed errors) into output and the documented exit statuses.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from kilnkeeper import __version__
from kilnkeeper.errors import KilnkeeperError
from kilnkeeper.members import create_member, get_member, list_members, set_member_status
from kilnkeeper.money import parse_cents
from kilnkeeper.render import emit, emit_error
from kilnkeeper.resources import KINDS, create_resource, list_resources
from kilnkeeper.store import Store

Handler = Callable[[Store, argparse.Namespace], object]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kilnkeeper", description=__doc__)
    parser.add_argument("--version", action="version", version=f"kilnkeeper {__version__}")
    parser.add_argument("--db", default="kilnkeeper.db", help="path to the studio database")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database if it does not exist")

    member = sub.add_parser("member", help="manage studio members")
    member_sub = member.add_subparsers(dest="member_command", required=True)
    add = member_sub.add_parser("add", help="add a member")
    add.add_argument("--name", required=True)
    add.add_argument("--email", required=True)
    add.add_argument("--phone")
    add.add_argument("--actor", required=True)
    listing = member_sub.add_parser("list", help="list members")
    listing.add_argument("--status")
    listing.add_argument("--search")
    show = member_sub.add_parser("show", help="show one member")
    show.add_argument("member_id", type=int)
    status = member_sub.add_parser("status", help="change a member's status")
    status.add_argument("member_id", type=int)
    status.add_argument("status")
    status.add_argument("--actor", required=True)

    resource = sub.add_parser("resource", help="manage bookable resources")
    resource_sub = resource.add_subparsers(dest="resource_command", required=True)
    radd = resource_sub.add_parser("add", help="add a resource")
    radd.add_argument("--kind", required=True, choices=KINDS)
    radd.add_argument("--name", required=True)
    radd.add_argument("--capacity", type=int, default=1)
    radd.add_argument("--max-temp-c", type=int)
    radd.add_argument("--hourly-rate", default="0", help="decimal amount, e.g. 6.00")
    radd.add_argument("--setup-minutes", type=int, default=0)
    radd.add_argument("--cleanup-minutes", type=int, default=0)
    radd.add_argument("--actor", required=True)
    rlist = resource_sub.add_parser("list", help="list resources")
    rlist.add_argument("--kind", choices=KINDS)
    rlist.add_argument("--status")

    return parser


def _cmd_init(store: Store, args: argparse.Namespace) -> object:
    return {"database": str(store.path), "schema_version": store.schema_version()}


def _cmd_member_add(store: Store, args: argparse.Namespace) -> object:
    member = create_member(
        store, name=args.name, email=args.email, phone=args.phone, actor=args.actor
    )
    return member.to_dict()


def _cmd_member_list(store: Store, args: argparse.Namespace) -> object:
    return [m.to_dict() for m in list_members(store, status=args.status, search=args.search)]


def _cmd_member_show(store: Store, args: argparse.Namespace) -> object:
    return get_member(store, args.member_id).to_dict()


def _cmd_member_status(store: Store, args: argparse.Namespace) -> object:
    return set_member_status(store, args.member_id, args.status, actor=args.actor).to_dict()


def _cmd_resource_add(store: Store, args: argparse.Namespace) -> object:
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


def _cmd_resource_list(store: Store, args: argparse.Namespace) -> object:
    return [r.to_dict() for r in list_resources(store, kind=args.kind, status=args.status)]


HANDLERS: dict[tuple[str, str | None], Handler] = {
    ("init", None): _cmd_init,
    ("member", "add"): _cmd_member_add,
    ("member", "list"): _cmd_member_list,
    ("member", "show"): _cmd_member_show,
    ("member", "status"): _cmd_member_status,
    ("resource", "add"): _cmd_resource_add,
    ("resource", "list"): _cmd_resource_list,
}


def _subcommand(args: argparse.Namespace) -> str | None:
    for attr in ("member_command", "resource_command"):
        value = getattr(args, attr, None)
        if value is not None:
            return str(value)
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = HANDLERS.get((args.command, _subcommand(args)))
    if handler is None:  # pragma: no cover - argparse restricts choices
        parser.error(f"unknown command: {args.command}")
    try:
        store = Store.open(args.db, create=args.command == "init")
        try:
            payload = handler(store, args)
        finally:
            store.close()
    except KilnkeeperError as error:
        emit_error(error.to_dict(), as_json=args.json)
        return error.exit_status
    emit(payload, as_json=args.json)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
