"""Storage commands: units, assignments, renewals, overdue."""

from __future__ import annotations

import argparse
from datetime import date

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.storage import create_unit, reprice_unit, set_unit_status
from kilnkeeper.storage_assign import (
    assign_unit,
    list_overdue,
    release_assignment,
    renew_assignment,
)
from kilnkeeper.storage_model import (
    ASSIGNMENT_STATUSES,
    UNIT_KINDS,
    UNIT_STATUSES,
    get_assignment,
    get_unit,
    list_assignments,
    list_units,
)
from kilnkeeper.storage_overdue import assess_overdue
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_date


def _date(raw: str | None) -> date:
    return date.fromisoformat(parse_date(raw)) if raw else date.today()


def register(sub: SubParsers) -> HandlerMap:
    storage = sub.add_parser("storage", help="locker and shelf storage rentals")
    commands = storage.add_subparsers(dest="storage_command", required=True)
    add = commands.add_parser("unit-add", help="add a storage unit")
    add.add_argument("--code", required=True)
    add.add_argument("--kind", choices=UNIT_KINDS, required=True)
    add.add_argument("--monthly-fee", required=True)
    add.add_argument("--deposit", default="0")
    add.add_argument("--location", default="")
    add.add_argument("--size", default="")
    add.add_argument("--notes", default="")
    add_actor(add)
    listing = commands.add_parser("unit-list", help="list storage units")
    listing.add_argument("--kind", choices=UNIT_KINDS)
    listing.add_argument("--status", choices=UNIT_STATUSES)
    add_page_args(listing)
    show = commands.add_parser("unit-show", help="show one storage unit")
    show.add_argument("unit_id", type=int)
    status = commands.add_parser("unit-status", help="change a unit status")
    status.add_argument("unit_id", type=int)
    status.add_argument("--status", choices=UNIT_STATUSES, required=True)
    add_actor(status)
    reprice = commands.add_parser("unit-reprice", help="reprice future assignments")
    reprice.add_argument("unit_id", type=int)
    reprice.add_argument("--monthly-fee", required=True)
    reprice.add_argument("--deposit", required=True)
    add_actor(reprice)
    assign = commands.add_parser("assign", help="assign a unit to a member")
    assign.add_argument("unit_id", type=int)
    assign.add_argument("--member", type=int, required=True)
    assign.add_argument("--starts", help="start date YYYY-MM-DD (default today)")
    assign.add_argument("--months", type=int, required=True)
    assign.add_argument("--contents", default="")
    add_actor(assign)
    assignments = commands.add_parser("assignments", help="list assignments")
    assignments.add_argument("--member", type=int)
    assignments.add_argument("--unit", type=int)
    assignments.add_argument("--status", choices=ASSIGNMENT_STATUSES)
    add_page_args(assignments)
    show_a = commands.add_parser("assignment-show", help="show one assignment")
    show_a.add_argument("assignment_id", type=int)
    renew = commands.add_parser("renew", help="renew an assignment")
    renew.add_argument("assignment_id", type=int)
    renew.add_argument("--months", type=int, required=True)
    add_actor(renew)
    release = commands.add_parser("release", help="release an assignment")
    release.add_argument("assignment_id", type=int)
    release.add_argument("--on", help="release date YYYY-MM-DD (default today)")
    release.add_argument("--damage-fee", default="0")
    release.add_argument("--note", default="")
    add_actor(release)
    overdue = commands.add_parser("overdue", help="list overdue assignments")
    overdue.add_argument("--as-of", help="date YYYY-MM-DD (default today)")
    assess = commands.add_parser("assess-overdue", help="charge overdue days")
    assess.add_argument("assignment_id", type=int)
    assess.add_argument("--through", help="date YYYY-MM-DD (default today)")
    assess.add_argument("--grace-days", type=int, default=0)
    add_actor(assess)
    return {
        ("storage", "unit-add"): _unit_add,
        ("storage", "unit-list"): _unit_list,
        ("storage", "unit-show"): _unit_show,
        ("storage", "unit-status"): _unit_status,
        ("storage", "unit-reprice"): _unit_reprice,
        ("storage", "assign"): _assign,
        ("storage", "assignments"): _assignments,
        ("storage", "assignment-show"): _assignment_show,
        ("storage", "renew"): _renew,
        ("storage", "release"): _release,
        ("storage", "overdue"): _overdue,
        ("storage", "assess-overdue"): _assess_overdue,
    }


def _unit_add(store: Store, args: argparse.Namespace) -> object:
    return create_unit(
        store,
        code=args.code,
        kind=args.kind,
        monthly_fee_cents=parse_cents(args.monthly_fee, field="monthly-fee"),
        deposit_cents=parse_cents(args.deposit, field="deposit"),
        location=args.location,
        size_label=args.size,
        notes=args.notes,
        actor=args.actor,
    ).to_dict()


def _unit_list(store: Store, args: argparse.Namespace) -> object:
    return [
        unit.to_dict()
        for unit in list_units(
            store, kind=args.kind, status=args.status, limit=args.limit, offset=args.offset
        )
    ]


def _unit_show(store: Store, args: argparse.Namespace) -> object:
    return get_unit(store, args.unit_id).to_dict()


def _unit_status(store: Store, args: argparse.Namespace) -> object:
    return set_unit_status(store, args.unit_id, args.status, actor=args.actor).to_dict()


def _unit_reprice(store: Store, args: argparse.Namespace) -> object:
    return reprice_unit(
        store,
        args.unit_id,
        monthly_fee_cents=parse_cents(args.monthly_fee, field="monthly-fee"),
        deposit_cents=parse_cents(args.deposit, field="deposit"),
        actor=args.actor,
    ).to_dict()


def _assign(store: Store, args: argparse.Namespace) -> object:
    return assign_unit(
        store,
        args.unit_id,
        args.member,
        starts_on=_date(args.starts),
        months=args.months,
        contents_note=args.contents,
        actor=args.actor,
    ).to_dict()


def _assignments(store: Store, args: argparse.Namespace) -> object:
    return [
        item.to_dict()
        for item in list_assignments(
            store,
            member_id=args.member,
            unit_id=args.unit,
            status=args.status,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _assignment_show(store: Store, args: argparse.Namespace) -> object:
    return get_assignment(store, args.assignment_id).to_dict()


def _renew(store: Store, args: argparse.Namespace) -> object:
    return renew_assignment(
        store, args.assignment_id, months=args.months, actor=args.actor
    ).to_dict()


def _release(store: Store, args: argparse.Namespace) -> object:
    return release_assignment(
        store,
        args.assignment_id,
        released_on=_date(args.on),
        damage_fee_cents=parse_cents(args.damage_fee, field="damage-fee"),
        note=args.note,
        actor=args.actor,
    ).to_dict()


def _overdue(store: Store, args: argparse.Namespace) -> object:
    return list_overdue(store, as_of=_date(args.as_of))


def _assess_overdue(store: Store, args: argparse.Namespace) -> object:
    return assess_overdue(
        store,
        args.assignment_id,
        through_on=_date(args.through),
        grace_days=args.grace_days,
        actor=args.actor,
    )
