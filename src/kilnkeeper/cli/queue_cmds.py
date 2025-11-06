"""Firing queue commands: enqueue, inspect, suggest, ETA."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.firing_queue import (
    KINDS,
    PRIORITIES,
    STATUSES,
    cancel_entry,
    enqueue_piece,
    expire_entries,
    get_entry,
    list_entries,
    queue_position,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.pieces import get_piece
from kilnkeeper.queue_eta import queue_eta
from kilnkeeper.queue_packing import suggest_loads
from kilnkeeper.resources import list_resources
from kilnkeeper.store import Store
from kilnkeeper.timewin import now_utc, parse_instant


def _payload(store: Store, entry_id: int) -> dict[str, object]:
    entry = get_entry(store, entry_id)
    payload = entry.to_dict()
    piece = get_piece(store, entry.piece_id)
    payload["member_id"] = piece.member_id
    payload["shelf_units"] = piece.shelf_units
    payload["position"] = queue_position(store, entry_id)
    capacities = [
        resource.capacity for resource in list_resources(store, kind="kiln") if resource.is_bookable
    ]
    payload["unschedulable"] = bool(capacities) and piece.shelf_units > max(capacities)
    waited = now_utc() - parse_instant(entry.enqueued_at)
    payload["wait_days"] = max(0, waited.days)
    return payload


def register(sub: SubParsers) -> HandlerMap:
    queue = sub.add_parser("queue", help="firing queue for waiting pieces")
    commands = queue.add_subparsers(dest="queue_command", required=True)

    enqueue = commands.add_parser("enqueue", help="queue a piece for firing")
    enqueue.add_argument("piece_id", type=int)
    enqueue.add_argument("--kind", choices=KINDS, required=True)
    enqueue.add_argument("--program", type=int)
    enqueue.add_argument("--kiln", type=int)
    enqueue.add_argument("--priority", choices=PRIORITIES, default="normal")
    enqueue.add_argument("--rush-fee", default="0")
    enqueue.add_argument("--not-before")
    enqueue.add_argument("--expires")
    add_actor(enqueue)

    listing = commands.add_parser("list", help="list queue entries")
    listing.add_argument("--kind", choices=KINDS)
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--member", type=int)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one queue entry")
    show.add_argument("entry_id", type=int)

    cancel = commands.add_parser("cancel", help="cancel a waiting entry")
    cancel.add_argument("entry_id", type=int)
    cancel.add_argument("--reason", default="")
    add_actor(cancel)

    sweep = commands.add_parser("sweep", help="expire entries past their expiry")
    add_actor(sweep)

    suggest = commands.add_parser("suggest", help="suggest packed loads (read-only)")
    suggest.add_argument("--kiln", type=int, required=True)
    suggest.add_argument("--program", type=int, required=True)
    suggest.add_argument("--start")
    suggest.add_argument("--loads", type=int, default=1)

    eta = commands.add_parser("eta", help="estimate when an entry might fire")
    eta.add_argument("entry_id", type=int)
    eta.add_argument("--kiln", type=int)
    eta.add_argument("--program", type=int)

    return {
        ("queue", "enqueue"): _enqueue,
        ("queue", "list"): _list,
        ("queue", "show"): _show,
        ("queue", "cancel"): _cancel,
        ("queue", "sweep"): _sweep,
        ("queue", "suggest"): _suggest,
        ("queue", "eta"): _eta,
    }


def _enqueue(store: Store, args: argparse.Namespace) -> object:
    entry = enqueue_piece(
        store,
        args.piece_id,
        kind=args.kind,
        actor=args.actor,
        preferred_program_id=args.program,
        preferred_kiln_resource_id=args.kiln,
        priority=args.priority,
        rush_fee_cents=parse_cents(args.rush_fee),
        not_before=parse_instant(args.not_before) if args.not_before else None,
        expires_at=parse_instant(args.expires) if args.expires else None,
    )
    return _payload(store, entry.id)


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        _payload(store, entry.id)
        for entry in list_entries(
            store,
            kind=args.kind,
            status=args.status,
            member_id=args.member,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return _payload(store, args.entry_id)


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_entry(store, args.entry_id, actor=args.actor, reason=args.reason).to_dict()


def _sweep(store: Store, args: argparse.Namespace) -> object:
    return [entry.to_dict() for entry in expire_entries(store, actor=args.actor)]


def _suggest(store: Store, args: argparse.Namespace) -> object:
    result = suggest_loads(
        store,
        kiln_resource_id=args.kiln,
        program_id=args.program,
        start=parse_instant(args.start) if args.start else None,
        max_loads=args.loads,
    )
    # An empty suggestion is a negative answer, not an error.
    result["_exit_status"] = 0 if result["pieces_suggested"] else 1
    return result


def _eta(store: Store, args: argparse.Namespace) -> object:
    return queue_eta(store, args.entry_id, kiln_resource_id=args.kiln, program_id=args.program)
