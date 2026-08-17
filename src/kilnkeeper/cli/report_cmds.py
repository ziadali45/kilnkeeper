"""Report commands: read-only, no actor, safe from cron."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers
from kilnkeeper.reports.commissions import commissions_report
from kilnkeeper.reports.exhibitions import exhibitions_report
from kilnkeeper.reports.firing_queue import firing_queue_report
from kilnkeeper.reports.gift_promo import gift_cards_report, promo_report
from kilnkeeper.reports.kilns import kilns_report
from kilnkeeper.reports.members import members_report
from kilnkeeper.reports.notifications import notifications_report
from kilnkeeper.reports.payment_plans import payment_plans_report
from kilnkeeper.reports.period import parse_period_bound, resolve_period
from kilnkeeper.reports.pieces import pieces_report
from kilnkeeper.reports.procurement import (
    open_orders_report,
    procurement_report,
    reorder_report,
)
from kilnkeeper.reports.revenue import GROUPINGS, revenue_report
from kilnkeeper.reports.storage import storage_report
from kilnkeeper.reports.tools import tools_report
from kilnkeeper.reports.utilisation import utilisation_report
from kilnkeeper.resources import KINDS
from kilnkeeper.shift_coverage import coverage_report
from kilnkeeper.store import Store


def _add_period(command: argparse.ArgumentParser) -> None:
    command.add_argument("--from", dest="from_raw", help="period start date or instant")
    command.add_argument("--to", dest="to_raw", help="period end date or instant (exclusive)")


def register(sub: SubParsers) -> HandlerMap:
    report = sub.add_parser("report", help="read-only studio reports")
    commands = report.add_subparsers(dest="report_command", required=True)

    utilisation = commands.add_parser("utilisation", help="resource utilisation")
    _add_period(utilisation)
    utilisation.add_argument("--kind", choices=KINDS)
    utilisation.add_argument("--resource", type=int)

    revenue = commands.add_parser("revenue", help="charged vs collected revenue")
    _add_period(revenue)
    revenue.add_argument("--group-by", choices=GROUPINGS, default="kind")

    pieces = commands.add_parser("pieces", help="piece aging and stale lists")
    pieces.add_argument("--as-of", help="snapshot date or instant (default now)")
    pieces.add_argument("--member", type=int)
    pieces.add_argument("--stale-days", type=int, default=14)
    pieces.add_argument("--limit", type=int, default=20)

    kilns = commands.add_parser("kilns", help="kiln fill, outcomes and fees")
    _add_period(kilns)
    kilns.add_argument("--kiln", type=int)
    kilns.add_argument("--program", type=int)

    members = commands.add_parser("members", help="member activity and inactive list")
    _add_period(members)
    members.add_argument("--inactive-days", type=int, default=60)
    members.add_argument("--include-inactive", action="store_true")
    members.add_argument("--limit", type=int, default=50)

    procurement = commands.add_parser("procurement", help="supplier spend and variance")
    _add_period(procurement)

    commands.add_parser("open-orders", help="open purchase orders and overdue flags")
    commands.add_parser("reorder", help="materials to reorder, net of stock on order")
    commands.add_parser("commissions", help="open commission pipeline and balances")
    gift = commands.add_parser("gift-cards", help="gift liability and expiry horizon")
    gift.add_argument("--expiring-days", type=int, default=30)
    commands.add_parser("promos", help="promotion performance from snapshots")
    commands.add_parser("exhibitions", help="exhibition entries, sales and commission")
    coverage = commands.add_parser("shift-coverage", help="kiln loads without technician cover")
    coverage.add_argument("--days", type=int, default=7)
    queue = commands.add_parser("firing-queue", help="waiting pieces, age and rush fees")
    queue.add_argument("--stale-days", type=int, default=14)
    queue.add_argument("--limit", type=int, default=20)
    commands.add_parser("notifications", help="outbox age, failures and opt-outs")
    commands.add_parser("storage", help="storage occupancy, deposits and overdue")
    commands.add_parser("tools", help="tool catalogue, overdue loans and deposits")
    commands.add_parser("payment-plans", help="live plans, outstanding and overdue")

    return {
        ("report", "utilisation"): _utilisation,
        ("report", "revenue"): _revenue,
        ("report", "pieces"): _pieces,
        ("report", "kilns"): _kilns,
        ("report", "members"): _members,
        ("report", "procurement"): _procurement,
        ("report", "open-orders"): _open_orders,
        ("report", "reorder"): _reorder,
        ("report", "commissions"): _commissions,
        ("report", "gift-cards"): _gift_cards,
        ("report", "promos"): _promos,
        ("report", "exhibitions"): _exhibitions,
        ("report", "shift-coverage"): _shift_coverage,
        ("report", "firing-queue"): _firing_queue,
        ("report", "notifications"): _notifications,
        ("report", "storage"): _storage,
        ("report", "tools"): _tools,
        ("report", "payment-plans"): _payment_plans,
    }


def _utilisation(store: Store, args: argparse.Namespace) -> object:
    return utilisation_report(
        store,
        resolve_period(args.from_raw, args.to_raw),
        kind=args.kind,
        resource_id=args.resource,
    )


def _revenue(store: Store, args: argparse.Namespace) -> object:
    return revenue_report(store, resolve_period(args.from_raw, args.to_raw), group_by=args.group_by)


def _pieces(store: Store, args: argparse.Namespace) -> object:
    return pieces_report(
        store,
        as_of=parse_period_bound(args.as_of, field="as-of") if args.as_of else None,
        member_id=args.member,
        stale_days=args.stale_days,
        limit=args.limit,
    )


def _kilns(store: Store, args: argparse.Namespace) -> object:
    return kilns_report(
        store,
        resolve_period(args.from_raw, args.to_raw),
        kiln_id=args.kiln,
        program_id=args.program,
    )


def _members(store: Store, args: argparse.Namespace) -> object:
    return members_report(
        store,
        resolve_period(args.from_raw, args.to_raw),
        inactive_days=args.inactive_days,
        include_inactive=args.include_inactive,
        limit=args.limit,
    )


def _procurement(store: Store, args: argparse.Namespace) -> object:
    return procurement_report(store, resolve_period(args.from_raw, args.to_raw))


def _open_orders(store: Store, args: argparse.Namespace) -> object:
    return open_orders_report(store)


def _reorder(store: Store, args: argparse.Namespace) -> object:
    return reorder_report(store)


def _commissions(store: Store, args: argparse.Namespace) -> object:
    return commissions_report(store)


def _gift_cards(store: Store, args: argparse.Namespace) -> object:
    return gift_cards_report(store, expiring_days=args.expiring_days)


def _promos(store: Store, args: argparse.Namespace) -> object:
    return promo_report(store)


def _exhibitions(store: Store, args: argparse.Namespace) -> object:
    return exhibitions_report(store)


def _shift_coverage(store: Store, args: argparse.Namespace) -> object:
    return coverage_report(store, days=args.days)


def _firing_queue(store: Store, args: argparse.Namespace) -> object:
    return firing_queue_report(store, stale_days=args.stale_days, limit=args.limit)


def _notifications(store: Store, args: argparse.Namespace) -> object:
    return notifications_report(store)


def _storage(store: Store, args: argparse.Namespace) -> object:
    return storage_report(store)


def _tools(store: Store, args: argparse.Namespace) -> object:
    return tools_report(store)


def _payment_plans(store: Store, args: argparse.Namespace) -> object:
    return payment_plans_report(store)
