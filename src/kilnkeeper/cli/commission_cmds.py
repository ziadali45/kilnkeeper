"""Commission commands: custom orders from quote to delivery."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.commission_cancel import cancel_commission
from kilnkeeper.commission_milestones import (
    add_milestone,
    complete_milestone,
    list_milestones,
    waive_milestone,
)
from kilnkeeper.commission_money import commission_money, pay_commission, pay_refund
from kilnkeeper.commission_pieces import ROLES, link_piece, list_commission_pieces, unlink_piece
from kilnkeeper.commissions import (
    DISPOSITIONS,
    STATUSES,
    accept_commission,
    create_commission,
    deliver_commission,
    get_commission,
    list_commissions,
    mark_ready,
    start_commission,
    update_commission,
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

    update = commands.add_parser("update", help="edit a commission")
    update.add_argument("commission_id", type=int)
    update.add_argument("--title")
    update.add_argument("--total")
    update.add_argument("--deposit-percent", type=int)
    update.add_argument("--due-on")
    update.add_argument("--clear-due-on", action="store_true")
    update.add_argument("--maker", type=int)
    update.add_argument("--notes")
    update.add_argument("--glaze-notes")
    add_actor(update)

    accept = commands.add_parser("accept", help="accept a quote and charge the deposit")
    accept.add_argument("commission_id", type=int)
    add_actor(accept)

    start = commands.add_parser("start", help="start work (deposit must be paid or waived)")
    start.add_argument("commission_id", type=int)
    start.add_argument("--waive-deposit", action="store_true")
    start.add_argument("--waiver-reason", default="")
    add_actor(start)

    pay = commands.add_parser("pay", help="record a client payment")
    pay.add_argument("commission_id", type=int)
    pay.add_argument("--amount", required=True)
    pay.add_argument("--method", default="cash")
    pay.add_argument("--reference", default="")
    pay.add_argument("--request-id")
    pay.add_argument("--gift-card")
    add_actor(pay)

    money = commands.add_parser("money", help="billed, paid and balance view")
    money.add_argument("commission_id", type=int)

    refund = commands.add_parser("pay-refund", help="pay out a cancellation refund")
    refund.add_argument("commission_id", type=int)
    refund.add_argument("--method", default="cash")
    refund.add_argument("--reference", default="")
    add_actor(refund)

    milestone = commands.add_parser("milestone-add", help="add a staged milestone")
    milestone.add_argument("commission_id", type=int)
    milestone.add_argument("--name", required=True)
    milestone.add_argument("--amount", default="0")
    milestone.add_argument("--due-on")
    milestone.add_argument("--note", default="")
    add_actor(milestone)

    milestones = commands.add_parser("milestones", help="list milestones")
    milestones.add_argument("commission_id", type=int)

    complete = commands.add_parser("milestone-complete", help="complete and charge a milestone")
    complete.add_argument("commission_id", type=int)
    complete.add_argument("milestone_id", type=int)
    add_actor(complete)

    waive = commands.add_parser("milestone-waive", help="waive a pending milestone")
    waive.add_argument("commission_id", type=int)
    waive.add_argument("milestone_id", type=int)
    waive.add_argument("--reason", default="")
    add_actor(waive)

    link = commands.add_parser("link-piece", help="link a piece to the commission")
    link.add_argument("commission_id", type=int)
    link.add_argument("piece_id", type=int)
    link.add_argument("--role", choices=ROLES, default="primary")
    add_actor(link)

    unlink = commands.add_parser("unlink-piece", help="unlink a piece")
    unlink.add_argument("commission_id", type=int)
    unlink.add_argument("piece_id", type=int)
    unlink.add_argument("--reason", required=True)
    add_actor(unlink)

    pieces = commands.add_parser("pieces", help="list linked pieces")
    pieces.add_argument("commission_id", type=int)
    pieces.add_argument("--all", action="store_true", help="include unlinked history")

    ready = commands.add_parser("ready", help="mark ready and charge the final balance")
    ready.add_argument("commission_id", type=int)
    ready.add_argument("--allow-short", action="store_true")
    ready.add_argument("--short-reason", default="")
    add_actor(ready)

    deliver = commands.add_parser("deliver", help="hand over the finished work")
    deliver.add_argument("commission_id", type=int)
    deliver.add_argument("--allow-balance-due", action="store_true")
    deliver.add_argument("--note", default="")
    add_actor(deliver)

    cancel = commands.add_parser("cancel", help="cancel with settlement")
    cancel.add_argument("commission_id", type=int)
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--disposition", choices=DISPOSITIONS, default="returned_as_is")
    add_actor(cancel)

    return {
        ("commission", "create"): _create,
        ("commission", "list"): _list,
        ("commission", "show"): _show,
        ("commission", "update"): _update,
        ("commission", "accept"): _accept,
        ("commission", "start"): _start,
        ("commission", "pay"): _pay,
        ("commission", "money"): _money,
        ("commission", "pay-refund"): _pay_refund,
        ("commission", "milestone-add"): _milestone_add,
        ("commission", "milestones"): _milestones,
        ("commission", "milestone-complete"): _milestone_complete,
        ("commission", "milestone-waive"): _milestone_waive,
        ("commission", "link-piece"): _link_piece,
        ("commission", "unlink-piece"): _unlink_piece,
        ("commission", "pieces"): _pieces,
        ("commission", "ready"): _ready,
        ("commission", "deliver"): _deliver,
        ("commission", "cancel"): _cancel,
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


def _update(store: Store, args: argparse.Namespace) -> object:
    return update_commission(
        store,
        args.commission_id,
        actor=args.actor,
        title=args.title,
        total_price_cents=parse_cents(args.total, field="total") if args.total else None,
        deposit_percent=args.deposit_percent,
        due_on=args.due_on,
        clear_due_on=args.clear_due_on,
        maker_member_id=args.maker,
        notes=args.notes,
        glaze_notes=args.glaze_notes,
    ).to_dict()


def _accept(store: Store, args: argparse.Namespace) -> object:
    return accept_commission(store, args.commission_id, actor=args.actor).to_dict()


def _start(store: Store, args: argparse.Namespace) -> object:
    return start_commission(
        store,
        args.commission_id,
        actor=args.actor,
        waive_deposit=args.waive_deposit,
        waiver_reason=args.waiver_reason,
    ).to_dict()


def _pay(store: Store, args: argparse.Namespace) -> object:
    return pay_commission(
        store,
        args.commission_id,
        amount_cents=parse_cents(args.amount, field="amount"),
        actor=args.actor,
        method=args.method,
        reference=args.reference,
        request_id=args.request_id,
        gift_card=args.gift_card,
    ).to_dict()


def _money(store: Store, args: argparse.Namespace) -> object:
    return commission_money(store, args.commission_id).to_dict()


def _pay_refund(store: Store, args: argparse.Namespace) -> object:
    return pay_refund(
        store,
        args.commission_id,
        actor=args.actor,
        method=args.method,
        reference=args.reference,
    )


def _milestone_add(store: Store, args: argparse.Namespace) -> object:
    return add_milestone(
        store,
        args.commission_id,
        name=args.name,
        actor=args.actor,
        amount_cents=parse_cents(args.amount, field="amount"),
        due_on=args.due_on,
        note=args.note,
    ).to_dict()


def _milestones(store: Store, args: argparse.Namespace) -> object:
    return [milestone.to_dict() for milestone in list_milestones(store, args.commission_id)]


def _milestone_complete(store: Store, args: argparse.Namespace) -> object:
    return complete_milestone(
        store, args.commission_id, args.milestone_id, actor=args.actor
    ).to_dict()


def _milestone_waive(store: Store, args: argparse.Namespace) -> object:
    return waive_milestone(
        store, args.commission_id, args.milestone_id, actor=args.actor, reason=args.reason
    ).to_dict()


def _link_piece(store: Store, args: argparse.Namespace) -> object:
    return link_piece(
        store, args.commission_id, args.piece_id, actor=args.actor, role=args.role
    ).to_dict()


def _unlink_piece(store: Store, args: argparse.Namespace) -> object:
    unlink_piece(store, args.commission_id, args.piece_id, actor=args.actor, reason=args.reason)
    return {"commission_id": args.commission_id, "piece_id": args.piece_id, "unlinked": True}


def _pieces(store: Store, args: argparse.Namespace) -> object:
    return [
        link.to_dict()
        for link in list_commission_pieces(store, args.commission_id, active_only=not args.all)
    ]


def _ready(store: Store, args: argparse.Namespace) -> object:
    return mark_ready(
        store,
        args.commission_id,
        actor=args.actor,
        allow_short=args.allow_short,
        short_reason=args.short_reason,
    ).to_dict()


def _deliver(store: Store, args: argparse.Namespace) -> object:
    return deliver_commission(
        store,
        args.commission_id,
        actor=args.actor,
        allow_balance_due=args.allow_balance_due,
        note=args.note,
    ).to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_commission(
        store,
        args.commission_id,
        actor=args.actor,
        reason=args.reason,
        piece_disposition=args.disposition,
    ).to_dict()
