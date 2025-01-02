"""Commission commands: custom orders from quote to delivery."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.commissions import (
    STATUSES,
    create_commission,
    get_commission,
    list_commissions,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    commission = sub.add_parser("commission", help="custom commission orders")
    commands = commission.add_subparsers(dest="commission_command", required=True)

    create = commands.add_parser("create", help="quote a new commission")
    create.add_argument("--client", type=int, required=True)
    create.add_argument("--title", required=True)
    create.add_argument("--total", required=True, help="total price, e.g. 250.00")
    create.add_argument("--quantity", type=int, default=1)
    create.add_argument("--deposit-percent", type=int, default=50)
    create.add_argument("--nonrefundable-percent", type=int, default=0)
    create.add_argument("--cancellation-fee-percent", type=int, default=0)
    create.add_argument("--due-on")
    create.add_argument("--maker", type=int)
    create.add_argument("--clay-body", default="")
    create.add_argument("--glaze-notes", default="")
    create.add_argument("--notes", default="")
    add_actor(create)

    listing = commands.add_parser("list", help="list commissions")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--client", type=int)
    listing.add_argument("--maker", type=int)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one commission")
    show.add_argument("commission_id", type=int)

    return {
        ("commission", "create"): _create,
        ("commission", "list"): _list,
        ("commission", "show"): _show,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    return create_commission(
        store,
        args.client,
        title=args.title,
        total_price_cents=parse_cents(args.total, field="total"),
        actor=args.actor,
        maker_member_id=args.maker,
        quantity=args.quantity,
        deposit_percent=args.deposit_percent,
        nonrefundable_deposit_percent=args.nonrefundable_percent,
        cancellation_fee_percent=args.cancellation_fee_percent,
        due_on=args.due_on,
        clay_body=args.clay_body,
        glaze_notes=args.glaze_notes,
        notes=args.notes,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        commission.to_dict()
        for commission in list_commissions(
            store,
            status=args.status,
            client_member_id=args.client,
            maker_member_id=args.maker,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_commission(store, args.commission_id).to_dict()
