"""Instructor, course and class commands."""

from __future__ import annotations

import argparse

from kilnkeeper.attendance import MARKS, issue_clay, record_attendance, roster
from kilnkeeper.class_sessions import (
    add_makeup_session,
    cancel_offering,
    cancel_session,
    complete_session,
    move_session,
)
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.cli.course_cmds import register_courses, register_instructors
from kilnkeeper.enrolments import enrol, list_enrolments, withdraw
from kilnkeeper.errors import ValidationError
from kilnkeeper.money import parse_cents
from kilnkeeper.offerings import STATUSES as OFFERING_STATUSES
from kilnkeeper.offerings import (
    get_offering,
    list_offerings,
    list_sessions,
    schedule_offering,
    schedule_weekly_offering,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_instant, parse_window


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(register_instructors(sub))
    handlers.update(register_courses(sub))
    handlers.update(_register_classes(sub))
    return handlers


def _register_classes(sub: SubParsers) -> HandlerMap:
    offering = sub.add_parser("class", help="scheduled class cohorts and sessions")
    commands = offering.add_subparsers(dest="class_command", required=True)

    schedule = commands.add_parser("schedule", help="schedule a cohort")
    schedule.add_argument("--course", type=int, required=True)
    schedule.add_argument("--instructor", type=int, required=True)
    schedule.add_argument("--room", type=int, required=True)
    schedule.add_argument(
        "--session",
        action="append",
        default=[],
        metavar="START/END",
        help="explicit session window, repeatable",
    )
    schedule.add_argument("--first-start", help="first weekly session, ISO-8601 with offset")
    schedule.add_argument("--timezone", help="IANA timezone for weekly scheduling")
    schedule.add_argument("--wheels", type=int, help="first-fit wheel count")
    schedule.add_argument("--resource", type=int, action="append", default=[])
    schedule.add_argument("--pay-per-session", help="decimal amount override")
    add_actor(schedule)

    listing = commands.add_parser("list", help="list offerings")
    listing.add_argument("--status", choices=OFFERING_STATUSES)
    listing.add_argument("--instructor", type=int)
    listing.add_argument("--course", type=int)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one offering with its sessions")
    show.add_argument("offering_id", type=int)

    roster_cmd = commands.add_parser("roster", help="students, attendance and sessions")
    roster_cmd.add_argument("offering_id", type=int)

    cancel = commands.add_parser("cancel", help="cancel a whole offering with refunds")
    cancel.add_argument("offering_id", type=int)
    cancel.add_argument("--reason", required=True)
    add_actor(cancel)

    enrol_cmd = commands.add_parser("enrol", help="enrol a member")
    enrol_cmd.add_argument("--offering", type=int, required=True)
    enrol_cmd.add_argument("--member", type=int, required=True)
    enrol_cmd.add_argument("--waitlist", action="store_true")
    enrol_cmd.add_argument("--gift-card")
    add_actor(enrol_cmd)

    enrolments = commands.add_parser("enrolments", help="list enrolments")
    enrolments.add_argument("--offering", type=int)
    enrolments.add_argument("--member", type=int)
    add_page_args(enrolments)

    withdraw_cmd = commands.add_parser("withdraw", help="withdraw an enrolment")
    withdraw_cmd.add_argument("enrolment_id", type=int)
    add_actor(withdraw_cmd)

    attendance = commands.add_parser("attendance", help="record an attendance mark")
    attendance.add_argument("--session", type=int, required=True)
    attendance.add_argument("--enrolment", type=int, required=True)
    attendance.add_argument("--mark", required=True, choices=MARKS)
    add_actor(attendance)

    clay = commands.add_parser("clay-issue", help="issue included clay")
    clay.add_argument("--enrolment", type=int, required=True)
    clay.add_argument("--grams", type=int, required=True)
    clay.add_argument("--session", type=int)
    add_actor(clay)

    session_list = commands.add_parser("session-list", help="list an offering's sessions")
    session_list.add_argument("offering_id", type=int)

    for name, help_text in (
        ("session-complete", "mark a session completed"),
        ("session-cancel", "cancel a session, releasing its resources"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("session_id", type=int)
        if name == "session-cancel":
            command.add_argument("--reason", required=True)
            command.add_argument("--refund", action="store_true")
        add_actor(command)

    move = commands.add_parser("session-move", help="move a session, re-checking conflicts")
    move.add_argument("session_id", type=int)
    move.add_argument("--start", required=True)
    move.add_argument("--end", required=True)
    add_actor(move)

    makeup = commands.add_parser("session-makeup", help="add a makeup session")
    makeup.add_argument("offering_id", type=int)
    makeup.add_argument("--start", required=True)
    makeup.add_argument("--end", required=True)
    add_actor(makeup)

    return {
        ("class", "schedule"): _class_schedule,
        ("class", "list"): _class_list,
        ("class", "show"): _class_show,
        ("class", "roster"): _class_roster,
        ("class", "cancel"): _class_cancel,
        ("class", "enrol"): _class_enrol,
        ("class", "enrolments"): _class_enrolments,
        ("class", "withdraw"): _class_withdraw,
        ("class", "attendance"): _class_attendance,
        ("class", "clay-issue"): _class_clay_issue,
        ("class", "session-list"): _class_session_list,
        ("class", "session-complete"): _class_session_complete,
        ("class", "session-cancel"): _class_session_cancel,
        ("class", "session-move"): _class_session_move,
        ("class", "session-makeup"): _class_session_makeup,
    }


def _class_schedule(store: Store, args: argparse.Namespace) -> object:
    pay = (
        parse_cents(args.pay_per_session, field="pay-per-session") if args.pay_per_session else None
    )
    if args.session and args.first_start:
        raise ValidationError("pass explicit --session windows or --first-start, not both")
    if args.first_start:
        if not args.timezone:
            raise ValidationError("weekly scheduling needs --timezone")
        offering = schedule_weekly_offering(
            store,
            course_id=args.course,
            instructor_id=args.instructor,
            room_resource_id=args.room,
            first_start=parse_instant(args.first_start, field="first-start"),
            timezone_name=args.timezone,
            actor=args.actor,
            wheel_count=args.wheels,
            resource_ids=args.resource or None,
            instructor_pay_cents_per_session=pay,
        )
    else:
        windows = []
        for raw in args.session:
            start, separator, end = raw.partition("/")
            if not separator:
                raise ValidationError(f"--session must be START/END, got {raw!r}")
            windows.append(parse_window(start, end))
        offering = schedule_offering(
            store,
            course_id=args.course,
            instructor_id=args.instructor,
            room_resource_id=args.room,
            windows=windows,
            actor=args.actor,
            wheel_count=args.wheels,
            resource_ids=args.resource or None,
            instructor_pay_cents_per_session=pay,
        )
    payload = offering.to_dict()
    payload["sessions"] = [session.to_dict() for session in list_sessions(store, offering.id)]
    return payload


def _class_list(store: Store, args: argparse.Namespace) -> object:
    return [
        item.to_dict()
        for item in list_offerings(
            store,
            status=args.status,
            instructor_id=args.instructor,
            course_id=args.course,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _class_show(store: Store, args: argparse.Namespace) -> object:
    offering = get_offering(store, args.offering_id)
    payload = offering.to_dict()
    payload["sessions"] = [session.to_dict() for session in list_sessions(store, offering.id)]
    return payload


def _class_roster(store: Store, args: argparse.Namespace) -> object:
    return roster(store, args.offering_id)


def _class_cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_offering(store, args.offering_id, actor=args.actor, reason=args.reason).to_dict()


def _class_enrol(store: Store, args: argparse.Namespace) -> object:
    return enrol(
        store,
        offering_id=args.offering,
        member_id=args.member,
        actor=args.actor,
        waitlist=args.waitlist,
        gift_card=args.gift_card,
    ).to_dict()


def _class_enrolments(store: Store, args: argparse.Namespace) -> object:
    return [
        item.to_dict()
        for item in list_enrolments(
            store,
            offering_id=args.offering,
            member_id=args.member,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _class_withdraw(store: Store, args: argparse.Namespace) -> object:
    return withdraw(store, args.enrolment_id, actor=args.actor).to_dict()


def _class_attendance(store: Store, args: argparse.Namespace) -> object:
    return record_attendance(
        store,
        session_id=args.session,
        enrolment_id=args.enrolment,
        mark=args.mark,
        actor=args.actor,
    )


def _class_clay_issue(store: Store, args: argparse.Namespace) -> object:
    return issue_clay(
        store,
        enrolment_id=args.enrolment,
        grams=args.grams,
        actor=args.actor,
        session_id=args.session,
    )


def _class_session_list(store: Store, args: argparse.Namespace) -> object:
    return [session.to_dict() for session in list_sessions(store, args.offering_id)]


def _class_session_complete(store: Store, args: argparse.Namespace) -> object:
    return complete_session(store, args.session_id, actor=args.actor).to_dict()


def _class_session_cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_session(
        store, args.session_id, actor=args.actor, reason=args.reason, refund=args.refund
    ).to_dict()


def _class_session_move(store: Store, args: argparse.Namespace) -> object:
    return move_session(
        store,
        args.session_id,
        parse_window(args.start, args.end),
        actor=args.actor,
    ).to_dict()


def _class_session_makeup(store: Store, args: argparse.Namespace) -> object:
    return add_makeup_session(
        store,
        args.offering_id,
        parse_window(args.start, args.end),
        actor=args.actor,
    ).to_dict()
