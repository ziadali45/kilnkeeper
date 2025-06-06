"""Exhibition commands: shows, entries, judging and sales."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.exhibitions import (
    STATUSES,
    cancel_exhibition,
    close_exhibition,
    create_exhibition,
    get_exhibition,
    list_exhibitions,
    open_exhibition,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_window


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(_register_shows(sub))
    return handlers


def _register_shows(sub: SubParsers) -> HandlerMap:
    show = sub.add_parser("exhibition", help="exhibitions in a reserved room")
    commands = show.add_subparsers(dest="exhibition_command", required=True)

    create = commands.add_parser("create", help="create a draft exhibition")
    create.add_argument("--name", required=True)
    create.add_argument("--room", type=int, required=True)
    create.add_argument("--starts", required=True, help="ISO instant")
    create.add_argument("--ends", required=True, help="ISO instant")
    create.add_argument("--entry-fee", default="0", help="e.g. 5.00")
    create.add_argument("--commission-percent", type=int, default=0)
    add_actor(create)

    listing = commands.add_parser("list", help="list exhibitions")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--room", type=int)
    add_page_args(listing)

    show_one = commands.add_parser("show", help="show one exhibition")
    show_one.add_argument("exhibition_id", type=int)

    for verb in ("open", "close"):
        parser = commands.add_parser(verb, help=f"{verb} an exhibition")
        parser.add_argument("exhibition_id", type=int)
        add_actor(parser)

    cancel = commands.add_parser("cancel", help="cancel an exhibition, refunding fees")
    cancel.add_argument("exhibition_id", type=int)
    cancel.add_argument("--reason", required=True)
    add_actor(cancel)

    return {
        ("exhibition", "create"): _create,
        ("exhibition", "list"): _list,
        ("exhibition", "show"): _show,
        ("exhibition", "open"): _open,
        ("exhibition", "close"): _close,
        ("exhibition", "cancel"): _cancel,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    return create_exhibition(
        store,
        name=args.name,
        room_resource_id=args.room,
        window=parse_window(args.starts, args.ends),
        actor=args.actor,
        entry_fee_cents=parse_cents(args.entry_fee),
        commission_percent=args.commission_percent,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        show.to_dict()
        for show in list_exhibitions(
            store,
            status=args.status,
            room_resource_id=args.room,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_exhibition(store, args.exhibition_id).to_dict()


def _open(store: Store, args: argparse.Namespace) -> object:
    return open_exhibition(store, args.exhibition_id, actor=args.actor).to_dict()


def _close(store: Store, args: argparse.Namespace) -> object:
    return close_exhibition(store, args.exhibition_id, actor=args.actor).to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_exhibition(
        store, args.exhibition_id, actor=args.actor, reason=args.reason
    ).to_dict()
