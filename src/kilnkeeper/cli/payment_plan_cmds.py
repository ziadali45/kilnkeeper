"""Payment plan commands: create, show, list, pay, sweep."""

from __future__ import annotations

import argparse
from datetime import date

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor
from kilnkeeper.money import parse_cents
from kilnkeeper.payment_plan_model import INTERVALS, plan_summary
from kilnkeeper.payment_plans import create_plan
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
    return {
        ("payment-plan", "create"): _create,
        ("payment-plan", "show"): _show,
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
