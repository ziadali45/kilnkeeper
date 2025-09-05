"""Staff, shift and timesheet commands."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.money import parse_cents
from kilnkeeper.staff import ROLES, STATUSES, add_staff, get_staff, list_staff, set_staff_status
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(_register_staff(sub))
    return handlers


def _register_staff(sub: SubParsers) -> HandlerMap:
    staff = sub.add_parser("staff", help="staff, shifts and timesheets")
    commands = staff.add_subparsers(dest="staff_command", required=True)

    add = commands.add_parser("add", help="add a staff member")
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=ROLES, required=True)
    add.add_argument("--hourly-rate", required=True, help="e.g. 20.00")
    add.add_argument("--member", type=int)
    add_actor(add)

    listing = commands.add_parser("list", help="list staff")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--role", choices=ROLES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one staff member")
    show.add_argument("staff_id", type=int)

    status = commands.add_parser("status", help="set staff status")
    status.add_argument("staff_id", type=int)
    status.add_argument("status", choices=STATUSES)
    add_actor(status)

    rate = commands.add_parser("rate", help="update hourly rate")
    rate.add_argument("staff_id", type=int)
    rate.add_argument("--hourly-rate", required=True, help="new rate, e.g. 21.50")
    add_actor(rate)

    schedule = commands.add_parser("shift-schedule", help="schedule a shift")
    schedule.add_argument("staff_id", type=int)
    schedule.add_argument("--starts", required=True)
    schedule.add_argument("--ends", required=True)
    schedule.add_argument("--role", choices=ROLES)
    schedule.add_argument("--notes", default="")
    add_actor(schedule)

    shifts = commands.add_parser("shift-list", help="list shifts")
    shifts.add_argument("--staff", type=int)
    shifts.add_argument("--status")
    shifts.add_argument("--role", choices=ROLES)
    add_page_args(shifts)

    for verb in ("shift-complete", "shift-cancel", "shift-no-show"):
        parser = commands.add_parser(verb, help=f"{verb} a shift")
        parser.add_argument("shift_id", type=int)
        add_actor(parser)

    sheet = commands.add_parser("timesheet", help="completed shifts and pay owed")
    sheet.add_argument("staff_id", type=int)

    pay = commands.add_parser("pay-timesheet", help="pay all unpaid completed shifts")
    pay.add_argument("staff_id", type=int)
    pay.add_argument("--method", default="transfer")
    pay.add_argument("--reference", default="")
    add_actor(pay)

    rota_add = commands.add_parser("rota-add", help="add a weekly rota template")
    rota_add.add_argument("staff_id", type=int)
    rota_add.add_argument("--weekday", type=int, required=True, help="0=Monday")
    rota_add.add_argument("--starts", required=True, help="HH:MM")
    rota_add.add_argument("--ends", required=True, help="HH:MM")
    rota_add.add_argument("--role", choices=ROLES)
    add_actor(rota_add)

    rota_list = commands.add_parser("rota-list", help="list rota templates")
    rota_list.add_argument("--staff", type=int)
    rota_list.add_argument("--status")

    rota_run = commands.add_parser("rota-run", help="materialise one rota week")
    rota_run.add_argument("--week-start", required=True, help="Monday YYYY-MM-DD")
    rota_run.add_argument("--staff", type=int)
    rota_run.add_argument("--weeks", type=int, default=1)
    add_actor(rota_run)

    swap = commands.add_parser("shift-swap", help="hand a shift to another person")
    swap.add_argument("shift_id", type=int)
    swap.add_argument("--to", type=int, required=True)
    add_actor(swap)

    leave_add = commands.add_parser("leave-add", help="record unavailability")
    leave_add.add_argument("staff_id", type=int)
    leave_add.add_argument("--starts", required=True)
    leave_add.add_argument("--ends", required=True)
    leave_add.add_argument("--reason", default="")
    add_actor(leave_add)

    leave_list = commands.add_parser("leave-list", help="list unavailability")
    leave_list.add_argument("--staff", type=int)
    leave_list.add_argument("--status")

    leave_cancel = commands.add_parser("leave-cancel", help="cancel unavailability")
    leave_cancel.add_argument("unavailability_id", type=int)
    add_actor(leave_cancel)

    return {
        ("staff", "leave-add"): _leave_add,
        ("staff", "leave-list"): _leave_list,
        ("staff", "leave-cancel"): _leave_cancel,
        ("staff", "shift-swap"): _shift_swap,
        ("staff", "rota-add"): _rota_add,
        ("staff", "rota-list"): _rota_list,
        ("staff", "rota-run"): _rota_run,
        ("staff", "shift-schedule"): _shift_schedule,
        ("staff", "shift-list"): _shift_list,
        ("staff", "shift-complete"): _shift_complete,
        ("staff", "shift-cancel"): _shift_cancel,
        ("staff", "shift-no-show"): _shift_no_show,
        ("staff", "timesheet"): _timesheet,
        ("staff", "pay-timesheet"): _pay_timesheet,
        ("staff", "add"): _add,
        ("staff", "list"): _list,
        ("staff", "show"): _show,
        ("staff", "status"): _status,
        ("staff", "rate"): _rate,
    }


def _add(store: Store, args: argparse.Namespace) -> object:
    return add_staff(
        store,
        name=args.name,
        role=args.role,
        hourly_rate_cents=parse_cents(args.hourly_rate),
        actor=args.actor,
        member_id=args.member,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        person.to_dict()
        for person in list_staff(
            store, status=args.status, role=args.role, limit=args.limit, offset=args.offset
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_staff(store, args.staff_id).to_dict()


def _status(store: Store, args: argparse.Namespace) -> object:
    return set_staff_status(store, args.staff_id, args.status, actor=args.actor).to_dict()


def _rate(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.staff import update_staff_rate

    return update_staff_rate(
        store,
        args.staff_id,
        hourly_rate_cents=parse_cents(args.hourly_rate),
        actor=args.actor,
    ).to_dict()


def _shift_schedule(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.shifts import schedule_shift
    from kilnkeeper.timewin import parse_window

    return schedule_shift(
        store,
        staff_id=args.staff_id,
        window=parse_window(args.starts, args.ends),
        actor=args.actor,
        role=args.role,
        notes=args.notes,
    ).to_dict()


def _shift_list(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.shifts import list_shifts

    return [
        shift.to_dict()
        for shift in list_shifts(
            store,
            staff_id=args.staff,
            status=args.status,
            role=args.role,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _shift_complete(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.shifts import complete_shift

    return complete_shift(store, args.shift_id, actor=args.actor).to_dict()


def _shift_cancel(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.shifts import cancel_shift

    return cancel_shift(store, args.shift_id, actor=args.actor).to_dict()


def _shift_no_show(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.shifts import no_show_shift

    return no_show_shift(store, args.shift_id, actor=args.actor).to_dict()


def _timesheet(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.timesheets import timesheet

    return timesheet(store, args.staff_id)


def _pay_timesheet(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.timesheets import pay_timesheet

    payments = pay_timesheet(
        store, args.staff_id, actor=args.actor, method=args.method, reference=args.reference
    )
    return {
        "payments": [payment.to_dict() for payment in payments],
        "total_cents": sum(payment.amount_cents for payment in payments),
    }


def _minute_of_day(raw: str) -> int:
    from kilnkeeper.errors import ValidationError

    parts = raw.strip().split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValidationError(f"time must be HH:MM, got {raw!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not 0 <= hour <= 24 or not 0 <= minute <= 59 or hour * 60 + minute > 1440:
        raise ValidationError(f"time must be within one day, got {raw!r}")
    return hour * 60 + minute


def _rota_add(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.rota import add_template

    return add_template(
        store,
        staff_id=args.staff_id,
        weekday=args.weekday,
        start_minute=_minute_of_day(args.starts),
        end_minute=_minute_of_day(args.ends),
        actor=args.actor,
        role=args.role,
    ).to_dict()


def _rota_list(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.rota import list_templates

    return [
        template.to_dict()
        for template in list_templates(store, staff_id=args.staff, status=args.status)
    ]


def _rota_run(store: Store, args: argparse.Namespace) -> object:
    from datetime import date

    from kilnkeeper.errors import ValidationError
    from kilnkeeper.rota import materialise_week

    try:
        week_start = date.fromisoformat(args.week_start)
    except ValueError as exc:
        raise ValidationError(f"week-start must be YYYY-MM-DD, got {args.week_start!r}") from exc
    if args.weeks == 1:
        return materialise_week(store, week_start=week_start, actor=args.actor, staff_id=args.staff)
    from kilnkeeper.rota import materialise_weeks

    return materialise_weeks(
        store, week_start=week_start, weeks=args.weeks, actor=args.actor, staff_id=args.staff
    )


def _shift_swap(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.shifts import swap_shift

    return swap_shift(store, args.shift_id, to_staff_id=args.to, actor=args.actor).to_dict()


def _leave_add(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.timewin import parse_window
    from kilnkeeper.unavailability import add_unavailability

    return add_unavailability(
        store,
        staff_id=args.staff_id,
        window=parse_window(args.starts, args.ends),
        actor=args.actor,
        reason=args.reason,
    ).to_dict()


def _leave_list(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.unavailability import list_unavailability

    return [
        record.to_dict()
        for record in list_unavailability(store, staff_id=args.staff, status=args.status)
    ]


def _leave_cancel(store: Store, args: argparse.Namespace) -> object:
    from kilnkeeper.unavailability import cancel_unavailability

    return cancel_unavailability(store, args.unavailability_id, actor=args.actor).to_dict()
