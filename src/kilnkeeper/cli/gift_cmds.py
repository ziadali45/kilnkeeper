"""Gift card commands: issue, balance, lifecycle, redeem."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timezone

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.gift_cards import (
    DIRECT_ISSUE_METHODS,
    STATUSES,
    adjust_gift_card,
    card_balance,
    card_balances,
    effective_status,
    get_card,
    get_card_by_code,
    list_cards,
    list_events,
    outstanding_liability_cents,
)
from kilnkeeper.gift_issue import issue_gift_card
from kilnkeeper.gift_lifecycle import (
    expire_cards,
    freeze_card,
    reload_card,
    replace_card,
    unfreeze_card,
    void_card,
)
from kilnkeeper.gift_redemption import redeem_to_member, reverse_redemption
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store
from kilnkeeper.timewin import now_utc, parse_date


def _payload(store: Store, card_id: int) -> dict[str, object]:
    card = get_card(store, card_id)
    balance = card_balance(store, card_id)
    payload = card.to_dict()
    payload["balance_cents"] = balance
    payload["effective_status"] = effective_status(card, balance, now=now_utc())
    return payload


def register(sub: SubParsers) -> HandlerMap:
    gift = sub.add_parser("gift", help="manage gift cards")
    commands = gift.add_subparsers(dest="gift_command", required=True)

    issue = commands.add_parser("issue", help="issue a gift card; code shown once")
    issue.add_argument("--amount", required=True, help="decimal amount, e.g. 50.00")
    issue.add_argument("--method", choices=DIRECT_ISSUE_METHODS, default="cash")
    issue.add_argument("--reference", default="")
    issue.add_argument("--purchaser", type=int)
    issue.add_argument("--recipient", type=int)
    issue.add_argument("--recipient-name", default="")
    issue.add_argument("--note", default="")
    issue.add_argument("--expires-on", help="YYYY-MM-DD")
    issue.add_argument("--request-id")
    add_actor(issue)

    balance = commands.add_parser("balance", help="balance for a presented code")
    balance.add_argument("code")

    show = commands.add_parser("show", help="show one card by id (staff side)")
    show.add_argument("card_id", type=int)

    listing = commands.add_parser("list", help="list gift cards")
    listing.add_argument("--status", choices=STATUSES)
    add_page_args(listing)

    events = commands.add_parser("events", help="card ledger events")
    events.add_argument("card_id", type=int)
    add_page_args(events)

    commands.add_parser("liability", help="outstanding gift card liability")

    for name, help_text in (
        ("freeze", "freeze a card"),
        ("unfreeze", "unfreeze a card"),
        ("void", "void a card and zero its balance"),
        ("replace", "replace a lost card; new code shown once"),
    ):
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("card_id", type=int)
        if name in ("freeze", "void", "replace"):
            parser.add_argument(
                "--reason", default="" if name == "freeze" else None, required=name != "freeze"
            )
        add_actor(parser)

    reload_parser = commands.add_parser("reload", help="top up a card")
    reload_parser.add_argument("card_id", type=int)
    reload_parser.add_argument("--amount", required=True)
    reload_parser.add_argument("--extend-days", type=int, default=0)
    reload_parser.add_argument("--note", default="")
    add_actor(reload_parser)

    adjust = commands.add_parser("adjust", help="signed desk correction, note required")
    adjust.add_argument("card_id", type=int)
    adjust.add_argument("--amount", required=True, help="signed decimal, e.g. -5.00")
    adjust.add_argument("--note", required=True)
    adjust.add_argument("--request-id")
    add_actor(adjust)

    sweep = commands.add_parser("expire-sweep", help="write off expired balances")
    add_actor(sweep)

    redeem = commands.add_parser("redeem", help="redeem a code into member billing")
    redeem.add_argument("code")
    redeem.add_argument("--member", type=int, required=True)
    redeem.add_argument("--amount", required=True)
    add_actor(redeem)

    reverse = commands.add_parser("reverse", help="reverse a redemption payment")
    reverse.add_argument("payment_id", type=int)
    reverse.add_argument("--reason", required=True)
    add_actor(reverse)

    return {
        ("gift", "issue"): _issue,
        ("gift", "balance"): _balance,
        ("gift", "show"): _show,
        ("gift", "list"): _list,
        ("gift", "events"): _events,
        ("gift", "liability"): _liability,
        ("gift", "freeze"): _freeze,
        ("gift", "unfreeze"): _unfreeze,
        ("gift", "void"): _void,
        ("gift", "replace"): _replace,
        ("gift", "reload"): _reload,
        ("gift", "adjust"): _adjust,
        ("gift", "expire-sweep"): _sweep,
        ("gift", "redeem"): _redeem,
        ("gift", "reverse"): _reverse,
    }


def _issue(store: Store, args: argparse.Namespace) -> object:
    expires = None
    if args.expires_on:
        expires = datetime.combine(
            date.fromisoformat(parse_date(args.expires_on)), time.min, tzinfo=timezone.utc
        )
    return issue_gift_card(
        store,
        amount_cents=parse_cents(args.amount),
        actor=args.actor,
        method=args.method,
        reference=args.reference,
        purchaser_member_id=args.purchaser,
        recipient_member_id=args.recipient,
        recipient_name=args.recipient_name,
        note=args.note,
        expires_at=expires,
        request_id=args.request_id,
    ).to_dict()


def _balance(store: Store, args: argparse.Namespace) -> object:
    return _payload(store, get_card_by_code(store, args.code).id)


def _show(store: Store, args: argparse.Namespace) -> object:
    return _payload(store, args.card_id)


def _list(store: Store, args: argparse.Namespace) -> object:
    cards = list_cards(store, status=args.status, limit=args.limit, offset=args.offset)
    balances = card_balances(store, [card.id for card in cards])
    payloads = []
    for card in cards:
        payload = card.to_dict()
        payload["balance_cents"] = balances[card.id]
        payload["effective_status"] = effective_status(card, balances[card.id], now=now_utc())
        payloads.append(payload)
    return payloads


def _events(store: Store, args: argparse.Namespace) -> object:
    return [
        event.to_dict()
        for event in list_events(store, args.card_id, limit=args.limit, offset=args.offset)
    ]


def _liability(store: Store, args: argparse.Namespace) -> object:
    return {"outstanding_liability_cents": outstanding_liability_cents(store)}


def _freeze(store: Store, args: argparse.Namespace) -> object:
    freeze_card(store, args.card_id, actor=args.actor, reason=args.reason or "")
    return _payload(store, args.card_id)


def _unfreeze(store: Store, args: argparse.Namespace) -> object:
    unfreeze_card(store, args.card_id, actor=args.actor)
    return _payload(store, args.card_id)


def _void(store: Store, args: argparse.Namespace) -> object:
    void_card(store, args.card_id, actor=args.actor, reason=args.reason)
    return _payload(store, args.card_id)


def _replace(store: Store, args: argparse.Namespace) -> object:
    return replace_card(store, args.card_id, actor=args.actor, reason=args.reason).to_dict()


def _reload(store: Store, args: argparse.Namespace) -> object:
    reload_card(
        store,
        args.card_id,
        amount_cents=parse_cents(args.amount),
        actor=args.actor,
        extend_days=args.extend_days,
        note=args.note,
    )
    return _payload(store, args.card_id)


def _adjust(store: Store, args: argparse.Namespace) -> object:
    adjust_gift_card(
        store,
        args.card_id,
        amount_cents=parse_cents(args.amount),
        actor=args.actor,
        note=args.note,
        request_id=args.request_id,
    )
    return _payload(store, args.card_id)


def _sweep(store: Store, args: argparse.Namespace) -> object:
    return [_payload(store, card.id) for card in expire_cards(store, actor=args.actor)]


def _redeem(store: Store, args: argparse.Namespace) -> object:
    return redeem_to_member(
        store,
        code=args.code,
        member_id=args.member,
        amount_cents=parse_cents(args.amount),
        actor=args.actor,
    ).to_dict()


def _reverse(store: Store, args: argparse.Namespace) -> object:
    return reverse_redemption(
        store, args.payment_id, actor=args.actor, reason=args.reason
    ).to_dict()
