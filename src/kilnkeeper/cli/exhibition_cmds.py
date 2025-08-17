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
    create.add_argument("--max-entries", type=int)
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

    entry_add = commands.add_parser("entry-add", help="enter a finished piece")
    entry_add.add_argument("exhibition_id", type=int)
    entry_add.add_argument("--piece", type=int, required=True)
    entry_add.add_argument("--asking-price", required=True, help="e.g. 90.00")
    add_actor(entry_add)

    entry_list = commands.add_parser("entry-list", help="list entries")
    entry_list.add_argument("exhibition_id", type=int)
    entry_list.add_argument("--status")
    add_page_args(entry_list)

    for verb in ("entry-accept", "entry-reject", "entry-withdraw", "entry-return"):
        parser = commands.add_parser(verb, help=f"{verb} an entry")
        parser.add_argument("entry_id", type=int)
        add_actor(parser)

    judge = commands.add_parser("entry-judge", help="record an award")
    judge.add_argument("entry_id", type=int)
    judge.add_argument("--judge", required=True)
    judge.add_argument("--award", required=True)
    judge.add_argument("--rank", type=int)
    add_actor(judge)

    sell = commands.add_parser("entry-sell", help="sell an accepted entry")
    sell.add_argument("entry_id", type=int)
    sell.add_argument("--method", default="cash")
    sell.add_argument("--buyer", type=int)
    sell.add_argument("--price", help="override asking price, e.g. 85.00")
    add_actor(sell)

    sales = commands.add_parser("sales", help="list exhibition sales")
    sales.add_argument("--payout-status", choices=("owed", "paid"))
    add_page_args(sales)

    price = commands.add_parser("entry-price", help="change an entry asking price")
    price.add_argument("entry_id", type=int)
    price.add_argument("--asking-price", required=True)
    add_actor(price)

    sale_return = commands.add_parser("sale-return", help="return a sold entry")
    sale_return.add_argument("sale_id", type=int)
    sale_return.add_argument("--reason", required=True)
    add_actor(sale_return)

    pay = commands.add_parser("pay-maker", help="pay the maker for a sale")
    pay.add_argument("sale_id", type=int)
    pay.add_argument("--method", default="cash")
    pay.add_argument("--reference", default="")
    add_actor(pay)

    return {
        ("exhibition", "entry-add"): _entry_add,
        ("exhibition", "entry-list"): _entry_list,
        ("exhibition", "entry-accept"): _entry_accept,
        ("exhibition", "entry-reject"): _entry_reject,
        ("exhibition", "entry-withdraw"): _entry_withdraw,
        ("exhibition", "entry-return"): _entry_return,
        ("exhibition", "entry-judge"): _entry_judge,
        ("exhibition", "entry-sell"): _entry_sell,
        ("exhibition", "sales"): _sales,
        ("exhibition", "pay-maker"): _pay_maker,
        ("exhibition", "entry-price"): _entry_price,
        ("exhibition", "sale-return"): _sale_return,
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
        max_entries=args.max_entries,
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


def _entry_add(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import add_entry

    return add_entry(
        store,
        exhibition_id=args.exhibition_id,
        piece_id=args.piece,
        asking_price_cents=parse_cents(args.asking_price),
        actor=args.actor,
    ).to_dict()


def _entry_list(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import list_entries

    return [
        entry.to_dict()
        for entry in list_entries(
            store,
            exhibition_id=args.exhibition_id,
            status=args.status,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _entry_accept(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import accept_entry

    return accept_entry(store, args.entry_id, actor=args.actor).to_dict()


def _entry_reject(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import reject_entry

    return reject_entry(store, args.entry_id, actor=args.actor).to_dict()


def _entry_withdraw(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import withdraw_entry

    return withdraw_entry(store, args.entry_id, actor=args.actor).to_dict()


def _entry_return(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import return_entry

    return return_entry(store, args.entry_id, actor=args.actor).to_dict()


def _entry_judge(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import judge_entry

    return judge_entry(
        store,
        args.entry_id,
        actor=args.actor,
        judge_name=args.judge,
        award_label=args.award,
        award_rank=args.rank,
    ).to_dict()


def _entry_sell(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_sales import sell_entry

    return sell_entry(
        store,
        args.entry_id,
        actor=args.actor,
        payment_method=args.method,
        buyer_member_id=args.buyer,
        price_cents=parse_cents(args.price) if args.price else None,
    ).to_dict()


def _sales(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_sales import list_sales

    return [
        sale.to_dict()
        for sale in list_sales(
            store, payout_status=args.payout_status, limit=args.limit, offset=args.offset
        )
    ]


def _pay_maker(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_sales import pay_maker

    return pay_maker(
        store, args.sale_id, actor=args.actor, method=args.method, reference=args.reference
    ).to_dict()


def _entry_price(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_entries import update_asking_price

    return update_asking_price(
        store,
        args.entry_id,
        asking_price_cents=parse_cents(args.asking_price),
        actor=args.actor,
    ).to_dict()


def _sale_return(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.exhibition_sales import return_sale

    return return_sale(store, args.sale_id, actor=args.actor, reason=args.reason).to_dict()
