"""Instructor, course and class commands."""

from __future__ import annotations

import argparse

from kilnkeeper.class_pay import instructor_statement, pay_instructor, void_instructor_payment
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.courses import (
    LEVELS,
    create_course,
    get_course,
    list_courses,
    retire_course,
    update_course_terms,
)
from kilnkeeper.courses import STATUSES as COURSE_STATUSES
from kilnkeeper.instructors import STATUSES as INSTRUCTOR_STATUSES
from kilnkeeper.instructors import (
    create_instructor,
    get_instructor,
    list_instructors,
    set_instructor_status,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(_register_instructors(sub))
    handlers.update(_register_courses(sub))
    return handlers


def _register_instructors(sub: SubParsers) -> HandlerMap:
    instructor = sub.add_parser("instructor", help="class instructors and their pay")
    commands = instructor.add_subparsers(dest="instructor_command", required=True)

    add = commands.add_parser("add", help="add an instructor")
    add.add_argument("--name", required=True)
    add.add_argument("--email", required=True)
    add.add_argument("--member", type=int, help="linked member id, if they are one")
    add.add_argument("--hourly-pay", default="0", help="decimal amount, e.g. 45.00")
    add_actor(add)

    listing = commands.add_parser("list", help="list instructors")
    listing.add_argument("--status", choices=INSTRUCTOR_STATUSES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one instructor")
    show.add_argument("instructor_id", type=int)

    status = commands.add_parser("status", help="activate or deactivate an instructor")
    status.add_argument("instructor_id", type=int)
    status.add_argument("new_status", choices=INSTRUCTOR_STATUSES)
    add_actor(status)

    pay = commands.add_parser("pay", help="record pay for a completed session")
    pay.add_argument("--session", type=int, required=True)
    pay.add_argument("--amount", help="decimal amount; default is the offering rate")
    pay.add_argument("--method", default="transfer", choices=("cash", "card", "transfer", "other"))
    pay.add_argument("--reference", default="")
    pay.add_argument("--pay-cancelled", action="store_true")
    add_actor(pay)

    void_pay = commands.add_parser("void-pay", help="void an instructor payment")
    void_pay.add_argument("payment_id", type=int)
    void_pay.add_argument("--reason", required=True)
    add_actor(void_pay)

    statement = commands.add_parser("statement", help="taught/paid/unpaid for an instructor")
    statement.add_argument("instructor_id", type=int)

    return {
        ("instructor", "add"): _instructor_add,
        ("instructor", "list"): _instructor_list,
        ("instructor", "show"): _instructor_show,
        ("instructor", "status"): _instructor_status,
        ("instructor", "pay"): _instructor_pay,
        ("instructor", "void-pay"): _instructor_void_pay,
        ("instructor", "statement"): _instructor_statement,
    }


def _instructor_add(store: Store, args: argparse.Namespace) -> object:
    return create_instructor(
        store,
        name=args.name,
        email=args.email,
        actor=args.actor,
        member_id=args.member,
        hourly_pay_cents=parse_cents(args.hourly_pay, field="hourly-pay"),
    ).to_dict()


def _instructor_list(store: Store, args: argparse.Namespace) -> object:
    return [
        item.to_dict()
        for item in list_instructors(
            store, status=args.status, limit=args.limit, offset=args.offset
        )
    ]


def _instructor_show(store: Store, args: argparse.Namespace) -> object:
    return get_instructor(store, args.instructor_id).to_dict()


def _instructor_status(store: Store, args: argparse.Namespace) -> object:
    return set_instructor_status(
        store, args.instructor_id, args.new_status, actor=args.actor
    ).to_dict()


def _instructor_pay(store: Store, args: argparse.Namespace) -> object:
    return pay_instructor(
        store,
        session_id=args.session,
        actor=args.actor,
        amount_cents=parse_cents(args.amount, field="amount") if args.amount else None,
        method=args.method,
        reference=args.reference,
        pay_cancelled=args.pay_cancelled,
    ).to_dict()


def _instructor_void_pay(store: Store, args: argparse.Namespace) -> object:
    return void_instructor_payment(
        store, args.payment_id, actor=args.actor, reason=args.reason
    ).to_dict()


def _instructor_statement(store: Store, args: argparse.Namespace) -> object:
    return instructor_statement(store, args.instructor_id)


def _register_courses(sub: SubParsers) -> HandlerMap:
    course = sub.add_parser("course", help="course templates")
    commands = course.add_subparsers(dest="course_command", required=True)

    add = commands.add_parser("add", help="add a course template")
    add.add_argument("--title", required=True)
    add.add_argument("--level", default="", choices=LEVELS)
    add.add_argument("--description", default="")
    add.add_argument("--sessions", type=int, default=1)
    add.add_argument("--session-minutes", type=int, default=120)
    add.add_argument("--capacity", type=int, default=1)
    add.add_argument("--fee", default="0", help="decimal amount, e.g. 240.00")
    add.add_argument("--clay-grams", type=int, default=0)
    add.add_argument("--clay-material", type=int)
    add.add_argument("--firing-units", type=int, default=0)
    add_actor(add)

    listing = commands.add_parser("list", help="list course templates")
    listing.add_argument("--status", choices=COURSE_STATUSES)
    listing.add_argument("--level", choices=LEVELS)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one course template")
    show.add_argument("course_id", type=int)

    retire = commands.add_parser("retire", help="retire a course template")
    retire.add_argument("course_id", type=int)
    add_actor(retire)

    update = commands.add_parser("update", help="edit template terms for future offerings")
    update.add_argument("course_id", type=int)
    update.add_argument("--title")
    update.add_argument("--fee", help="decimal amount")
    update.add_argument("--capacity", type=int)
    update.add_argument("--sessions", type=int)
    update.add_argument("--session-minutes", type=int)
    add_actor(update)

    return {
        ("course", "add"): _course_add,
        ("course", "list"): _course_list,
        ("course", "show"): _course_show,
        ("course", "retire"): _course_retire,
        ("course", "update"): _course_update,
    }


def _course_add(store: Store, args: argparse.Namespace) -> object:
    return create_course(
        store,
        title=args.title,
        actor=args.actor,
        level=args.level,
        description=args.description,
        session_count=args.sessions,
        session_minutes=args.session_minutes,
        capacity=args.capacity,
        fee_cents=parse_cents(args.fee, field="fee"),
        clay_grams_included=args.clay_grams,
        clay_material_id=args.clay_material,
        firing_units_included=args.firing_units,
    ).to_dict()


def _course_list(store: Store, args: argparse.Namespace) -> object:
    return [
        item.to_dict()
        for item in list_courses(
            store,
            status=args.status,
            level=args.level,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _course_show(store: Store, args: argparse.Namespace) -> object:
    return get_course(store, args.course_id).to_dict()


def _course_retire(store: Store, args: argparse.Namespace) -> object:
    return retire_course(store, args.course_id, actor=args.actor).to_dict()


def _course_update(store: Store, args: argparse.Namespace) -> object:
    return update_course_terms(
        store,
        args.course_id,
        actor=args.actor,
        title=args.title,
        fee_cents=parse_cents(args.fee, field="fee") if args.fee else None,
        capacity=args.capacity,
        session_count=args.sessions,
        session_minutes=args.session_minutes,
    ).to_dict()
