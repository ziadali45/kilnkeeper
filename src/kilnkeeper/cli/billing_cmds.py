"""Billing commands: charges, payments, balances and statements."""

from __future__ import annotations

import argparse

from kilnkeeper.billing import (
    PAYMENT_METHODS,
    create_charge,
    list_charges,
    list_payments,
    member_balance_cents,
    record_payment,
    void_charge,
    void_payment,
)
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import format_cents, parse_cents
from kilnkeeper.statements import member_statement
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    billing = sub.add_parser("billing", help="member charges, payments and balances")
    commands = billing.add_subparsers(dest="billing_command", required=True)

    charge = commands.add_parser("charge", help="raise a manual charge")
    charge.add_argument("--member", type=int, required=True)
    charge.add_argument("--amount", required=True, help="decimal amount, e.g. 12.50")
    charge.add_argument("--description", required=True)
    add_actor(charge)

    adjust = commands.add_parser("adjust", help="signed adjustment, e.g. a goodwill credit")
    adjust.add_argument("--member", type=int, required=True)
    adjust.add_argument("--amount", required=True, help="signed decimal amount, e.g. -5.00")
    adjust.add_argument("--description", required=True)
    add_actor(adjust)

    pay = commands.add_parser("pay", help="record a payment from a member")
    pay.add_argument("--member", type=int, required=True)
    pay.add_argument("--amount", required=True, help="decimal amount, e.g. 12.50")
    pay.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    pay.add_argument("--reference", default="")
    add_actor(pay)

    balance = commands.add_parser("balance", help="show what a member owes")
    balance.add_argument("member_id", type=int)

    statement = commands.add_parser("statement", help="chronological ledger for a member")
    statement.add_argument("member_id", type=int)

    charges = commands.add_parser("charges", help="list a member's charges")
    charges.add_argument("member_id", type=int)
    charges.add_argument("--include-voided", action="store_true")
    add_page_args(charges)

    payments = commands.add_parser("payments", help="list a member's payments")
    payments.add_argument("member_id", type=int)
    payments.add_argument("--include-voided", action="store_true")
    add_page_args(payments)

    for name, help_text in (
        ("void-charge", "void a charge with a reason"),
        ("void-payment", "void a payment with a reason"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("entry_id", type=int)
        command.add_argument("--reason", required=True)
        add_actor(command)

    return {
        ("billing", "charge"): _charge,
        ("billing", "adjust"): _adjust,
        ("billing", "pay"): _pay,
        ("billing", "balance"): _balance,
        ("billing", "statement"): _statement,
        ("billing", "charges"): _charges,
        ("billing", "payments"): _payments,
        ("billing", "void-charge"): _void_charge,
        ("billing", "void-payment"): _void_payment,
    }


def _charge(store: Store, args: argparse.Namespace) -> object:
    charge = create_charge(
        store,
        member_id=args.member,
        kind="manual",
        amount_cents=parse_cents(args.amount),
        description=args.description,
        actor=args.actor,
    )
    return charge.to_dict()


def _adjust(store: Store, args: argparse.Namespace) -> object:
    charge = create_charge(
        store,
        member_id=args.member,
        kind="adjustment",
        amount_cents=parse_cents(args.amount),
        description=args.description,
        actor=args.actor,
    )
    return charge.to_dict()


def _pay(store: Store, args: argparse.Namespace) -> object:
    payment = record_payment(
        store,
        member_id=args.member,
        amount_cents=parse_cents(args.amount),
        method=args.method,
        reference=args.reference,
        actor=args.actor,
    )
    return payment.to_dict()


def _balance(store: Store, args: argparse.Namespace) -> object:
    cents = member_balance_cents(store, args.member_id)
    return {"member_id": args.member_id, "balance_cents": cents, "balance": format_cents(cents)}


def _statement(store: Store, args: argparse.Namespace) -> object:
    return [entry.to_dict() for entry in member_statement(store, args.member_id)]


def _charges(store: Store, args: argparse.Namespace) -> object:
    charges = list_charges(
        store,
        member_id=args.member_id,
        include_voided=args.include_voided,
        limit=args.limit,
        offset=args.offset,
    )
    return [charge.to_dict() for charge in charges]


def _payments(store: Store, args: argparse.Namespace) -> object:
    payments = list_payments(
        store,
        member_id=args.member_id,
        include_voided=args.include_voided,
        limit=args.limit,
        offset=args.offset,
    )
    return [payment.to_dict() for payment in payments]


def _void_charge(store: Store, args: argparse.Namespace) -> object:
    return void_charge(store, args.entry_id, actor=args.actor, reason=args.reason).to_dict()


def _void_payment(store: Store, args: argparse.Namespace) -> object:
    return void_payment(store, args.entry_id, actor=args.actor, reason=args.reason).to_dict()
