"""Piece commands: create, list, show, transition, history."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.glaze_reports import piece_cost
from kilnkeeper.pieces import (
    STATES,
    create_piece,
    get_piece,
    list_pieces,
    piece_history,
    state_counts,
    transition_piece,
)
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    piece = sub.add_parser("piece", help="manage clay pieces and their lifecycle")
    commands = piece.add_subparsers(dest="piece_command", required=True)

    create = commands.add_parser("create", help="register a newly thrown piece")
    create.add_argument("--member", type=int, required=True)
    create.add_argument("--title", required=True)
    create.add_argument("--clay-body", required=True)
    create.add_argument("--weight-grams", type=int, required=True)
    create.add_argument("--shelf-units", type=int, default=1)
    create.add_argument("--shelf", type=int, help="shelf resource id the piece sits on")
    add_actor(create)

    listing = commands.add_parser("list", help="list pieces")
    listing.add_argument("--member", type=int)
    listing.add_argument("--state", choices=STATES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one piece")
    show.add_argument("piece_id", type=int)

    transition = commands.add_parser("transition", help="move a piece to a new state")
    transition.add_argument("piece_id", type=int)
    transition.add_argument("state", choices=STATES)
    transition.add_argument("--note", default="")
    add_actor(transition)

    history = commands.add_parser("history", help="show a piece's state history")
    history.add_argument("piece_id", type=int)
    add_page_args(history)

    commands.add_parser("counts", help="count pieces by lifecycle state")

    cost = commands.add_parser("cost", help="glaze and firing cost of one piece")
    cost.add_argument("piece_id", type=int)

    return {
        ("piece", "create"): _create,
        ("piece", "list"): _list,
        ("piece", "show"): _show,
        ("piece", "transition"): _transition,
        ("piece", "history"): _history,
        ("piece", "counts"): _counts,
        ("piece", "cost"): _cost,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    piece = create_piece(
        store,
        member_id=args.member,
        title=args.title,
        clay_body=args.clay_body,
        weight_grams=args.weight_grams,
        shelf_units=args.shelf_units,
        shelf_resource_id=args.shelf,
        actor=args.actor,
    )
    return piece.to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    pieces = list_pieces(
        store, member_id=args.member, state=args.state, limit=args.limit, offset=args.offset
    )
    return [p.to_dict() for p in pieces]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_piece(store, args.piece_id).to_dict()


def _transition(store: Store, args: argparse.Namespace) -> object:
    piece = transition_piece(store, args.piece_id, args.state, actor=args.actor, note=args.note)
    return piece.to_dict()


def _history(store: Store, args: argparse.Namespace) -> object:
    events = piece_history(store, args.piece_id, limit=args.limit, offset=args.offset)
    return [event.to_dict() for event in events]


def _counts(store: Store, args: argparse.Namespace) -> object:
    return state_counts(store)


def _cost(store: Store, args: argparse.Namespace) -> object:
    return piece_cost(store, args.piece_id).to_dict()
