"""Membership commands: plans, periods, freezes and allowance."""

from __future__ import annotations

import argparse
from datetime import datetime

from kilnkeeper.allowance import ALLOWANCES, allowance_balance, allowance_events
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.membership_changes import cancel_period, change_plan, freeze_period, unfreeze_period
from kilnkeeper.membership_plans import PLAN_STATUSES, create_plan, list_plans, retire_plan
from kilnkeeper.memberships import (
    get_period,
    list_periods,
    membership_status,
    renew_period,
    sell_period,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, parse_instant


def _instant(raw: str | None) -> datetime | None:
    return None if raw is None else parse_instant(raw)


def register(sub: SubParsers) -> HandlerMap:
    plan = sub.add_parser("plan", help="membership plan templates")
    plan_commands = plan.add_subparsers(dest="plan_command", required=True)

    plan_add = plan_commands.add_parser("add", help="create a membership plan")
    plan_add.add_argument("--name", required=True)
    plan_add.add_argument("--price", required=True, help="decimal amount, e.g. 90.00")
    plan_add.add_argument("--period-days", type=int, required=True)
    plan_add.add_argument("--wheel-minutes", type=int, default=0)
    plan_add.add_argument("--firing-units", type=int, default=0)
    plan_add.add_argument("--max-freeze-days", type=int, default=0)
    plan_add.add_argument("--grace-days", type=int, default=0)
    add_actor(plan_add)

    plan_list = plan_commands.add_parser("list", help="list membership plans")
    plan_list.add_argument("--status", choices=PLAN_STATUSES)
    add_page_args(plan_list)

    plan_retire = plan_commands.add_parser("retire", help="retire a plan from new sales")
    plan_retire.add_argument("plan_id", type=int)
    add_actor(plan_retire)

    membership = sub.add_parser("membership", help="member membership periods")
    commands = membership.add_subparsers(dest="membership_command", required=True)

    sell = commands.add_parser("sell", help="sell a membership period")
    sell.add_argument("--member", type=int, required=True)
    sell.add_argument("--plan", type=int, required=True)
    sell.add_argument("--starts-at", help="ISO-8601 datetime; defaults to now")
    sell.add_argument("--promo", action="append", default=[])
    sell.add_argument("--gift-card")
    add_actor(sell)

    renew = commands.add_parser("renew", help="renew from the latest period")
    renew.add_argument("--member", type=int, required=True)
    renew.add_argument("--plan", type=int)
    renew.add_argument("--starts-at", help="ISO-8601 datetime; defaults to previous end")
    add_actor(renew)

    show = commands.add_parser("show", help="membership status for a member")
    show.add_argument("--member", type=int, required=True)
    show.add_argument("--at", help="ISO-8601 datetime; defaults to now")

    listing = commands.add_parser("list", help="list membership periods")
    listing.add_argument("--member", type=int)
    listing.add_argument("--expiring-within-days", type=int)
    add_page_args(listing)

    freeze = commands.add_parser("freeze", help="freeze a period, extending its end")
    freeze.add_argument("period_id", type=int)
    freeze.add_argument("--from", dest="from_at", required=True, help="ISO-8601 datetime")
    freeze.add_argument("--to", dest="to_at", required=True, help="ISO-8601 datetime")
    freeze.add_argument("--reason", required=True)
    add_actor(freeze)

    unfreeze = commands.add_parser("unfreeze", help="lift a freeze early")
    unfreeze.add_argument("period_id", type=int)
    add_actor(unfreeze)

    change = commands.add_parser("change-plan", help="move to a new plan mid-period")
    change.add_argument("period_id", type=int)
    change.add_argument("--plan", type=int, required=True)
    change.add_argument("--at", help="ISO-8601 datetime; defaults to now")
    add_actor(change)

    cancel = commands.add_parser("cancel", help="cancel a period with a prorated refund")
    cancel.add_argument("period_id", type=int)
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--at", help="ISO-8601 datetime; defaults to now")
    add_actor(cancel)

    allowance = commands.add_parser("allowance", help="allowance ledger for a period")
    allowance.add_argument("period_id", type=int)
    add_page_args(allowance)

    return {
        ("plan", "add"): _plan_add,
        ("plan", "list"): _plan_list,
        ("plan", "retire"): _plan_retire,
        ("membership", "sell"): _sell,
        ("membership", "renew"): _renew,
        ("membership", "show"): _show,
        ("membership", "list"): _list,
        ("membership", "freeze"): _freeze,
        ("membership", "unfreeze"): _unfreeze,
        ("membership", "change-plan"): _change_plan,
        ("membership", "cancel"): _cancel,
        ("membership", "allowance"): _allowance,
    }


def _plan_add(store: Store, args: argparse.Namespace) -> object:
    plan = create_plan(
        store,
        name=args.name,
        price_cents=parse_cents(args.price, field="price"),
        period_days=args.period_days,
        included_wheel_minutes=args.wheel_minutes,
        included_firing_units=args.firing_units,
        max_freeze_days=args.max_freeze_days,
        grace_days=args.grace_days,
        actor=args.actor,
    )
    return plan.to_dict()


def _plan_list(store: Store, args: argparse.Namespace) -> object:
    plans = list_plans(store, status=args.status, limit=args.limit, offset=args.offset)
    return [plan.to_dict() for plan in plans]


def _plan_retire(store: Store, args: argparse.Namespace) -> object:
    return retire_plan(store, args.plan_id, actor=args.actor).to_dict()


def _sell(store: Store, args: argparse.Namespace) -> object:
    period = sell_period(
        store,
        member_id=args.member,
        plan_id=args.plan,
        actor=args.actor,
        starts_at=_instant(args.starts_at),
        promo_codes=args.promo,
        gift_card=args.gift_card,
    )
    return period.to_dict()


def _renew(store: Store, args: argparse.Namespace) -> object:
    period = renew_period(
        store,
        member_id=args.member,
        plan_id=args.plan,
        actor=args.actor,
        starts_at=_instant(args.starts_at),
    )
    return period.to_dict()


def _show(store: Store, args: argparse.Namespace) -> object:
    return membership_status(store, args.member, at=_instant(args.at))


def _list(store: Store, args: argparse.Namespace) -> object:
    periods = list_periods(
        store,
        member_id=args.member,
        expiring_within_days=args.expiring_within_days,
        limit=args.limit,
        offset=args.offset,
    )
    return [period.to_dict() for period in periods]


def _freeze(store: Store, args: argparse.Namespace) -> object:
    window = Window(
        parse_instant(args.from_at, field="from"), parse_instant(args.to_at, field="to")
    )
    freeze = freeze_period(store, args.period_id, window, reason=args.reason, actor=args.actor)
    return {"freeze": freeze.to_dict(), "period": get_period(store, args.period_id).to_dict()}


def _unfreeze(store: Store, args: argparse.Namespace) -> object:
    freeze = unfreeze_period(store, args.period_id, actor=args.actor)
    return {"freeze": freeze.to_dict(), "period": get_period(store, args.period_id).to_dict()}


def _change_plan(store: Store, args: argparse.Namespace) -> object:
    period = change_plan(
        store, args.period_id, new_plan_id=args.plan, actor=args.actor, at=_instant(args.at)
    )
    return period.to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    period = cancel_period(
        store, args.period_id, reason=args.reason, actor=args.actor, at=_instant(args.at)
    )
    return period.to_dict()


def _allowance(store: Store, args: argparse.Namespace) -> object:
    period = get_period(store, args.period_id)
    return {
        "period": period.to_dict(),
        "remaining": {
            allowance: allowance_balance(store, period.id, allowance) for allowance in ALLOWANCES
        },
        "events": [
            event.to_dict()
            for event in allowance_events(store, period.id, limit=args.limit, offset=args.offset)
        ],
    }
