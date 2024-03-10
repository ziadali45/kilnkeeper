"""Member commands: add, list, show, status."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.members import create_member, get_member, list_members, set_member_status
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    member = sub.add_parser("member", help="manage studio members")
    commands = member.add_subparsers(dest="member_command", required=True)

    add = commands.add_parser("add", help="add a member")
    add.add_argument("--name", required=True)
    add.add_argument("--email", required=True)
    add.add_argument("--phone")
    add_actor(add)

    listing = commands.add_parser("list", help="list members")
    listing.add_argument("--status")
    listing.add_argument("--search")
    add_page_args(listing)

    show = commands.add_parser("show", help="show one member")
    show.add_argument("member_id", type=int)

    status = commands.add_parser("status", help="change a member's status")
    status.add_argument("member_id", type=int)
    status.add_argument("status")
    add_actor(status)

    return {
        ("member", "add"): _add,
        ("member", "list"): _list,
        ("member", "show"): _show,
        ("member", "status"): _status,
    }


def _add(store: Store, args: argparse.Namespace) -> object:
    member = create_member(
        store, name=args.name, email=args.email, phone=args.phone, actor=args.actor
    )
    return member.to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    members = list_members(
        store, status=args.status, search=args.search, limit=args.limit, offset=args.offset
    )
    return [m.to_dict() for m in members]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_member(store, args.member_id).to_dict()


def _status(store: Store, args: argparse.Namespace) -> object:
    return set_member_status(store, args.member_id, args.status, actor=args.actor).to_dict()
