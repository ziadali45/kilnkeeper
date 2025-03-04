"""Booking commands: create, list, show, cancel, complete."""

from __future__ import annotations

import argparse

from kilnkeeper.bookings import (
    STATUSES,
    cancel_booking,
    complete_booking,
    create_booking,
    get_booking,
    list_bookings,
)
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_window


def register(sub: SubParsers) -> HandlerMap:
    booking = sub.add_parser("booking", help="manage resource bookings")
    commands = booking.add_subparsers(dest="booking_command", required=True)

    create = commands.add_parser("create", help="book a resource for a member")
    create.add_argument("--member", type=int, required=True)
    create.add_argument("--resource", type=int, required=True)
    create.add_argument("--start", required=True, help="ISO-8601 with timezone")
    create.add_argument("--end", required=True, help="ISO-8601 with timezone")
    create.add_argument("--quantity", type=int, default=1)
    create.add_argument("--request-id")
    create.add_argument("--promo", action="append", default=[])
    create.add_argument("--gift-card")
    add_actor(create)

    listing = commands.add_parser("list", help="list bookings")
    listing.add_argument("--member", type=int)
    listing.add_argument("--resource", type=int)
    listing.add_argument("--status", choices=STATUSES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one booking")
    show.add_argument("booking_id", type=int)

    cancel = commands.add_parser("cancel", help="cancel a booking (late fees may apply)")
    cancel.add_argument("booking_id", type=int)
    add_actor(cancel)

    complete = commands.add_parser("complete", help="mark a booking completed or no-show")
    complete.add_argument("booking_id", type=int)
    complete.add_argument("--no-show", action="store_true")
    add_actor(complete)

    return {
        ("booking", "create"): _create,
        ("booking", "list"): _list,
        ("booking", "show"): _show,
        ("booking", "cancel"): _cancel,
        ("booking", "complete"): _complete,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    booking = create_booking(
        store,
        member_id=args.member,
        resource_id=args.resource,
        window=parse_window(args.start, args.end),
        quantity=args.quantity,
        actor=args.actor,
        request_id=args.request_id,
        promo_codes=args.promo,
        gift_card=args.gift_card,
    )
    return booking.to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    bookings = list_bookings(
        store,
        member_id=args.member,
        resource_id=args.resource,
        status=args.status,
        limit=args.limit,
        offset=args.offset,
    )
    return [booking.to_dict() for booking in bookings]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_booking(store, args.booking_id).to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_booking(store, args.booking_id, actor=args.actor).to_dict()


def _complete(store: Store, args: argparse.Namespace) -> object:
    booking = complete_booking(store, args.booking_id, actor=args.actor, no_show=args.no_show)
    return booking.to_dict()
