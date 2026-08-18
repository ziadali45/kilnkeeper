"""Payment plan commands: create, show, list, pay, sweep."""

from __future__ import annotations

import argparse
from datetime import date

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.payment_plan_model import INTERVALS, PLAN_STATUSES, list_plans, plan_summary
from kilnkeeper.payment_plan_sweep import (
    cancel_plan,
    sweep_payment_plans,
    waive_late_fee,
)
from kilnkeeper.payment_plans import create_plan, pay_plan
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    plan = sub.add_parser("payment-plan", help="instalment payment plans")
    commands = plan.add_subparsers(dest="payment_plan_command", required=True)
    create = commands.add_parser("create", help="create a payment plan")
    create.add_argument("--member", type=int, required=True)
    create.add_argument("--instalments", type=int, required=True)
    create.add_argument("--interval", choices=INTERVALS, required=True)
    create.add_argument("--first-due", required=True)
    create.add_argument("--amount")
    create.add_argument("--down-payment", default="0")
    create.add_argument("--down-method", default="cash")
    create.add_argument("--grace-days", type=int, default=3)
    create.add_argument("--late-fee-percent", type=int, default=0)
    create.add_argument("--late-fee-cap")
    create.add_argument("--default-after", type=int, default=2)
    add_actor(create)
    show = commands.add_parser("show", help="show one plan")
    show.add_argument("plan_id", type=int)
    listing = commands.add_parser("list", help="list payment plans")
    listing.add_argument("--member", type=int)
    listing.add_argument("--status", choices=PLAN_STATUSES)
    add_page_args(listing)
    pay = commands.add_parser("pay", help="pay a plan instalment")
    pay.add_argument("plan_id", type=int)
    pay.add_argument("--amount", required=True)
    pay.add_argument("--method", default="cash")
    pay.add_argument("--reference", default="")
    add_actor(pay)
    sweep = commands.add_parser("sweep", help="assess fees and defaults")
    add_actor(sweep)
    waive = commands.add_parser("waive-fee", help="waive a late fee")
    waive.add_argument("instalment_id", type=int)
    waive.add_argument("--reason", required=True)
    add_actor(waive)
    cancel = commands.add_parser("cancel", help="cancel a plan")
    cancel.add_argument("plan_id", type=int)
    cancel.add_argument("--reason", required=True)
    add_actor(cancel)
    return {
        ("payment-plan", "create"): _create,
        ("payment-plan", "show"): _show,
        ("payment-plan", "list"): _list,
        ("payment-plan", "pay"): _pay,
        ("payment-plan", "sweep"): _sweep,
        ("payment-plan", "waive-fee"): _waive,
        ("payment-plan", "cancel"): _cancel,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    plan = create_plan(
        store,
        member_id=args.member,
        instalment_count=args.instalments,
        interval=args.interval,
        first_due_on=args.first_due,
        actor=args.actor,
        amount_cents=parse_cents(args.amount, field="amount") if args.amount else None,
        down_payment_cents=parse_cents(args.down_payment, field="down-payment"),
        down_payment_method=args.down_method,
        grace_days=args.grace_days,
        late_fee_percent=args.late_fee_percent,
        late_fee_cap_cents=(
            parse_cents(args.late_fee_cap, field="late-fee-cap") if args.late_fee_cap else None
        ),
        default_after_missed=args.default_after,
    )
    return plan_summary(store, plan.id, as_of=date.today())


def _show(store: Store, args: argparse.Namespace) -> object:
    return plan_summary(store, args.plan_id, as_of=date.today())


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        plan.to_dict()
        for plan in list_plans(
            store,
            member_id=args.member,
            status=args.status,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _pay(store: Store, args: argparse.Namespace) -> object:
    return pay_plan(
        store,
        args.plan_id,
        amount_cents=parse_cents(args.amount, field="amount"),
        actor=args.actor,
        method=args.method,
        reference=args.reference,
    )


def _sweep(store: Store, args: argparse.Namespace) -> object:
    return sweep_payment_plans(store, actor=args.actor)


def _waive(store: Store, args: argparse.Namespace) -> object:
    instalment = waive_late_fee(store, args.instalment_id, actor=args.actor, reason=args.reason)
    return instalment.to_dict(date.today())


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_plan(store, args.plan_id, actor=args.actor, reason=args.reason).to_dict()
