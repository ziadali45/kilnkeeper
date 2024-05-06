"""Waitlist commands: join, list, show, claim, decline, cancel, sweep, promote."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_instant, parse_window
from kilnkeeper.waitlist import (
    STATUSES,
    WaitlistEntry,
    cancel_entry,
    decline_entry,
    expire_waitlist,
    get_entry,
    join_waitlist,
    list_entries,
    promote_waitlist,
    queue_position,
)
from kilnkeeper.waitlist_claim import claim_entry


def register(sub: SubParsers) -> HandlerMap:
    waitlist = sub.add_parser("waitlist", help="queue for full resources")
    commands = waitlist.add_subparsers(dest="waitlist_command", required=True)

    join = commands.add_parser("join", help="join the queue for a blocked window")
    join.add_argument("--member", type=int, required=True)
    join.add_argument("--resource", type=int, required=True)
    join.add_argument("--start", required=True, help="ISO-8601 with timezone")
    join.add_argument("--end", required=True, help="ISO-8601 with timezone")
    join.add_argument("--quantity", type=int, default=1)
    join.add_argument("--expires", help="stop being eligible at this ISO-8601 instant")
    add_actor(join)

    listing = commands.add_parser("list", help="list waitlist entries")
    listing.add_argument("--member", type=int)
    listing.add_argument("--resource", type=int)
    listing.add_argument("--status", choices=STATUSES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one waitlist entry")
    show.add_argument("entry_id", type=int)

    for name, help_text in (
        ("claim", "claim an offered entry, creating its booking"),
        ("decline", "decline an offer, re-offering the slot"),
        ("cancel", "cancel a waiting or offered entry"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("entry_id", type=int)
        add_actor(command)

    sweep = commands.add_parser("sweep", help="expire stale entries and re-offer")
    sweep.add_argument("--resource", type=int)
    add_actor(sweep)

    promote = commands.add_parser("promote", help="run a promotion scan for a resource")
    promote.add_argument("--resource", type=int, required=True)
    add_actor(promote)

    return {
        ("waitlist", "join"): _join,
        ("waitlist", "list"): _list,
        ("waitlist", "show"): _show,
        ("waitlist", "claim"): _claim,
        ("waitlist", "decline"): _decline,
        ("waitlist", "cancel"): _cancel,
        ("waitlist", "sweep"): _sweep,
        ("waitlist", "promote"): _promote,
    }


def _with_position(store: Store, entry: WaitlistEntry) -> dict[str, object]:
    payload = entry.to_dict()
    if entry.status in ("waiting", "offered"):
        payload["position"] = queue_position(store, entry)
    return payload


def _join(store: Store, args: argparse.Namespace) -> object:
    entry = join_waitlist(
        store,
        member_id=args.member,
        resource_id=args.resource,
        window=parse_window(args.start, args.end),
        quantity=args.quantity,
        expires_at=parse_instant(args.expires, field="expires") if args.expires else None,
        actor=args.actor,
    )
    return _with_position(store, entry)


def _list(store: Store, args: argparse.Namespace) -> object:
    entries = list_entries(
        store,
        member_id=args.member,
        resource_id=args.resource,
        status=args.status,
        limit=args.limit,
        offset=args.offset,
    )
    return [_with_position(store, entry) for entry in entries]


def _show(store: Store, args: argparse.Namespace) -> object:
    return _with_position(store, get_entry(store, args.entry_id))


def _claim(store: Store, args: argparse.Namespace) -> object:
    return claim_entry(store, args.entry_id, actor=args.actor).to_dict()


def _decline(store: Store, args: argparse.Namespace) -> object:
    return decline_entry(store, args.entry_id, actor=args.actor).to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_entry(store, args.entry_id, actor=args.actor).to_dict()


def _sweep(store: Store, args: argparse.Namespace) -> object:
    expired = expire_waitlist(store, actor=args.actor, resource_id=args.resource)
    return [entry.to_dict() for entry in expired]


def _promote(store: Store, args: argparse.Namespace) -> object:
    offered = promote_waitlist(store, args.resource, actor=args.actor)
    return [entry.to_dict() for entry in offered]
