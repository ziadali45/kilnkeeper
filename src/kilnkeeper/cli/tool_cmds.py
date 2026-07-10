"""Tool library commands: catalogue, checkout, return, lost."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_instant
from kilnkeeper.tool_checkout import checkout, extend_loan
from kilnkeeper.tool_loans import add_tool, set_tool_status
from kilnkeeper.tool_model import (
    CATEGORIES,
    CONDITIONS,
    LOAN_STATUSES,
    TOOL_STATUSES,
    get_loan,
    get_tool,
    list_loans,
    list_tools,
)
from kilnkeeper.tool_return import mark_found, mark_lost, return_loan


def register(sub: SubParsers) -> HandlerMap:
    tool = sub.add_parser("tool", help="tool library and equipment loans")
    commands = tool.add_subparsers(dest="tool_command", required=True)
    add = commands.add_parser("add", help="add a tool")
    add.add_argument("--code", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--category", choices=CATEGORIES, required=True)
    add.add_argument("--replacement-value", required=True)
    add.add_argument("--deposit", default="0")
    add.add_argument("--daily-overdue-fee", default="0")
    add.add_argument("--condition", choices=CONDITIONS, default="good")
    add.add_argument("--notes", default="")
    add_actor(add)
    listing = commands.add_parser("list", help="list tools")
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--status", choices=TOOL_STATUSES)
    add_page_args(listing)
    show = commands.add_parser("show", help="show one tool")
    show.add_argument("tool_id", type=int)
    status = commands.add_parser("status", help="change tool status")
    status.add_argument("tool_id", type=int)
    status.add_argument("status", choices=("available", "out_of_service", "retired"))
    status.add_argument("--condition", choices=CONDITIONS)
    status.add_argument("--note", default="")
    add_actor(status)
    out = commands.add_parser("checkout", help="check a tool out")
    out.add_argument("tool_id", type=int)
    out.add_argument("--member", type=int, required=True)
    out.add_argument("--due", help="due instant ISO-8601 with timezone")
    out.add_argument("--notes", default="")
    add_actor(out)
    loans = commands.add_parser("loan-list", help="list tool loans")
    loans.add_argument("--tool", type=int)
    loans.add_argument("--member", type=int)
    loans.add_argument("--status", choices=LOAN_STATUSES)
    add_page_args(loans)
    loan_show = commands.add_parser("loan-show", help="show one loan")
    loan_show.add_argument("loan_id", type=int)
    extend = commands.add_parser("extend", help="extend a loan")
    extend.add_argument("loan_id", type=int)
    extend.add_argument("--due", required=True)
    add_actor(extend)
    back = commands.add_parser("return", help="return a tool")
    back.add_argument("loan_id", type=int)
    back.add_argument("--condition", choices=CONDITIONS, required=True)
    back.add_argument("--damage-fee", default="0")
    back.add_argument("--note", default="")
    add_actor(back)
    lost = commands.add_parser("lost", help="write off a lost tool")
    lost.add_argument("loan_id", type=int)
    lost.add_argument("--reason", required=True)
    add_actor(lost)
    found = commands.add_parser("found", help="record a found tool")
    found.add_argument("tool_id", type=int)
    found.add_argument("--condition", choices=CONDITIONS, required=True)
    found.add_argument("--note", default="")
    add_actor(found)
    return {
        ("tool", "add"): _add,
        ("tool", "list"): _list,
        ("tool", "show"): _show,
        ("tool", "status"): _status,
        ("tool", "checkout"): _checkout,
        ("tool", "loan-list"): _loan_list,
        ("tool", "loan-show"): _loan_show,
        ("tool", "extend"): _extend,
        ("tool", "return"): _return,
        ("tool", "lost"): _lost,
        ("tool", "found"): _found,
    }


def _add(store: Store, args: argparse.Namespace) -> object:
    return add_tool(
        store,
        code=args.code,
        name=args.name,
        category=args.category,
        replacement_value_cents=parse_cents(args.replacement_value, field="replacement-value"),
        deposit_cents=parse_cents(args.deposit, field="deposit"),
        daily_overdue_fee_cents=parse_cents(args.daily_overdue_fee, field="daily-overdue-fee"),
        condition=args.condition,
        notes=args.notes,
        actor=args.actor,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        tool.to_dict()
        for tool in list_tools(
            store, category=args.category, status=args.status, limit=args.limit, offset=args.offset
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_tool(store, args.tool_id).to_dict()


def _status(store: Store, args: argparse.Namespace) -> object:
    return set_tool_status(
        store, args.tool_id, args.status, condition=args.condition, note=args.note, actor=args.actor
    ).to_dict()


def _checkout(store: Store, args: argparse.Namespace) -> object:
    return checkout(
        store,
        args.tool_id,
        args.member,
        due_at=parse_instant(args.due, field="due") if args.due else None,
        notes=args.notes,
        actor=args.actor,
    ).to_dict()


def _loan_list(store: Store, args: argparse.Namespace) -> object:
    return [
        loan.to_dict()
        for loan in list_loans(
            store,
            tool_id=args.tool,
            member_id=args.member,
            status=args.status,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _loan_show(store: Store, args: argparse.Namespace) -> object:
    return get_loan(store, args.loan_id).to_dict()


def _extend(store: Store, args: argparse.Namespace) -> object:
    return extend_loan(
        store, args.loan_id, new_due_at=parse_instant(args.due, field="due"), actor=args.actor
    ).to_dict()


def _return(store: Store, args: argparse.Namespace) -> object:
    return return_loan(
        store,
        args.loan_id,
        condition_in=args.condition,
        damage_fee_cents=parse_cents(args.damage_fee, field="damage-fee"),
        note=args.note,
        actor=args.actor,
    ).to_dict()


def _lost(store: Store, args: argparse.Namespace) -> object:
    return mark_lost(store, args.loan_id, reason=args.reason, actor=args.actor).to_dict()


def _found(store: Store, args: argparse.Namespace) -> object:
    return mark_found(
        store, args.tool_id, condition=args.condition, note=args.note, actor=args.actor
    ).to_dict()
