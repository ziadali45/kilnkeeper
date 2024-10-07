"""Kiln commands: firing programs and kiln loads."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.errors import ValidationError
from kilnkeeper.kiln_maintenance import (
    SERVICE_KINDS,
    all_kiln_health,
    kiln_health,
    list_service_records,
    record_service,
    set_profile,
)
from kilnkeeper.load_items import add_piece_to_load, remove_piece_from_load
from kilnkeeper.loads import (
    OUTCOMES,
    cancel_load,
    cool_load,
    get_load,
    list_loads,
    load_items,
    plan_load,
    start_load,
    unload_load,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.programs import KINDS, create_program, list_programs
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_window


def register(sub: SubParsers) -> HandlerMap:
    program = sub.add_parser("program", help="manage firing programs")
    program_cmds = program.add_subparsers(dest="program_command", required=True)
    create = program_cmds.add_parser("create", help="create a firing program")
    create.add_argument("--name", required=True)
    create.add_argument("--kind", required=True, choices=KINDS)
    create.add_argument("--target-temp-c", type=int, required=True)
    create.add_argument("--ramp-c-per-hour", type=int, required=True)
    create.add_argument("--hold-minutes", type=int, default=0)
    create.add_argument("--cool-minutes", type=int, default=0)
    create.add_argument("--fee-per-unit", default="0", help="decimal amount per shelf unit")
    add_actor(create)
    listing = program_cmds.add_parser("list", help="list firing programs")
    listing.add_argument("--kind", choices=KINDS)
    add_page_args(listing)

    load = sub.add_parser("load", help="manage kiln loads")
    load_cmds = load.add_subparsers(dest="load_command", required=True)
    plan = load_cmds.add_parser("plan", help="plan a kiln load")
    plan.add_argument("--kiln", type=int, required=True, help="kiln resource id")
    plan.add_argument("--program", type=int, required=True)
    plan.add_argument("--start", required=True, help="ISO-8601 with timezone")
    plan.add_argument("--end", required=True, help="ISO-8601 with timezone")
    plan.add_argument("--maintenance-override", default="", help="reason to fire an overdue kiln")
    add_actor(plan)

    load_listing = load_cmds.add_parser("list", help="list kiln loads")
    load_listing.add_argument("--kiln", type=int)
    load_listing.add_argument("--state")
    add_page_args(load_listing)

    show = load_cmds.add_parser("show", help="show one kiln load")
    show.add_argument("load_id", type=int)

    items = load_cmds.add_parser("items", help="list the pieces in a load")
    items.add_argument("load_id", type=int)

    for name, help_text in (
        ("add-piece", "add a piece to a planned load"),
        ("remove-piece", "remove a piece from a planned load"),
    ):
        command = load_cmds.add_parser(name, help=help_text)
        command.add_argument("load_id", type=int)
        command.add_argument("piece_id", type=int)
        add_actor(command)

    for name, help_text in (
        ("start", "start firing a planned load"),
        ("cool", "mark a firing load as cooling"),
        ("cancel", "cancel a planned load, returning its pieces"),
    ):
        command = load_cmds.add_parser(name, help=help_text)
        command.add_argument("load_id", type=int)
        if name == "start":
            command.add_argument(
                "--maintenance-override",
                default="",
                help="reason to fire an overdue kiln",
            )
        add_actor(command)

    unload = load_cmds.add_parser("unload", help="unload a cooled kiln")
    unload.add_argument("load_id", type=int)
    unload.add_argument(
        "--outcome",
        action="append",
        default=[],
        metavar="PIECE_ID=OUTCOME",
        help=f"per-piece outcome, one of {OUTCOMES}; repeatable",
    )
    add_actor(unload)

    kiln = sub.add_parser("kiln", help="kiln element maintenance")
    kiln_cmds = kiln.add_subparsers(dest="kiln_command", required=True)
    profile = kiln_cmds.add_parser("profile", help="set the element service interval")
    profile.add_argument("kiln_id", type=int)
    profile.add_argument("--interval-firings", type=int, required=True)
    profile.add_argument("--warn-percent", type=int, default=80)
    profile.add_argument("--baseline-firings", type=int, default=None)
    add_actor(profile)
    health = kiln_cmds.add_parser("health", help="element wear for one or all kilns")
    health.add_argument("kiln_id", type=int, nargs="?")
    service = kiln_cmds.add_parser("service", help="record kiln service")
    service.add_argument("kiln_id", type=int)
    service.add_argument("--kind", required=True, choices=SERVICE_KINDS)
    service.add_argument("--notes", default="")
    add_actor(service)
    service_list = kiln_cmds.add_parser("service-list", help="service history")
    service_list.add_argument("kiln_id", type=int)
    add_page_args(service_list)

    return {
        ("program", "create"): _program_create,
        ("program", "list"): _program_list,
        ("load", "plan"): _load_plan,
        ("load", "list"): _load_list,
        ("load", "show"): _load_show,
        ("load", "items"): _load_items,
        ("load", "add-piece"): _load_add_piece,
        ("load", "remove-piece"): _load_remove_piece,
        ("load", "start"): _load_start,
        ("load", "cool"): _load_cool,
        ("load", "cancel"): _load_cancel,
        ("load", "unload"): _load_unload,
        ("kiln", "profile"): _kiln_profile,
        ("kiln", "health"): _kiln_health,
        ("kiln", "service"): _kiln_service,
        ("kiln", "service-list"): _kiln_service_list,
    }


def _program_create(store: Store, args: argparse.Namespace) -> object:
    program = create_program(
        store,
        name=args.name,
        kind=args.kind,
        target_temp_c=args.target_temp_c,
        ramp_c_per_hour=args.ramp_c_per_hour,
        hold_minutes=args.hold_minutes,
        cool_minutes=args.cool_minutes,
        fee_per_unit_cents=parse_cents(args.fee_per_unit, field="fee per unit"),
        actor=args.actor,
    )
    return program.to_dict()


def _program_list(store: Store, args: argparse.Namespace) -> object:
    programs = list_programs(store, kind=args.kind, limit=args.limit, offset=args.offset)
    return [p.to_dict() for p in programs]


def _load_plan(store: Store, args: argparse.Namespace) -> object:
    load = plan_load(
        store,
        kiln_resource_id=args.kiln,
        program_id=args.program,
        window=parse_window(args.start, args.end),
        actor=args.actor,
        maintenance_override_reason=args.maintenance_override,
    )
    return load.to_dict()


def _load_list(store: Store, args: argparse.Namespace) -> object:
    loads = list_loads(
        store, kiln_resource_id=args.kiln, state=args.state, limit=args.limit, offset=args.offset
    )
    return [load.to_dict() for load in loads]


def _load_show(store: Store, args: argparse.Namespace) -> object:
    return get_load(store, args.load_id).to_dict()


def _load_items(store: Store, args: argparse.Namespace) -> object:
    return [item.to_dict() for item in load_items(store, args.load_id)]


def _load_add_piece(store: Store, args: argparse.Namespace) -> object:
    item = add_piece_to_load(store, args.load_id, args.piece_id, actor=args.actor)
    return item.to_dict()


def _load_remove_piece(store: Store, args: argparse.Namespace) -> object:
    remove_piece_from_load(store, args.load_id, args.piece_id, actor=args.actor)
    return {"load_id": args.load_id, "piece_id": args.piece_id, "removed": True}


def _load_start(store: Store, args: argparse.Namespace) -> object:
    return start_load(
        store,
        args.load_id,
        actor=args.actor,
        maintenance_override_reason=args.maintenance_override,
    ).to_dict()


def _load_cool(store: Store, args: argparse.Namespace) -> object:
    return cool_load(store, args.load_id, actor=args.actor).to_dict()


def _load_cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_load(store, args.load_id, actor=args.actor).to_dict()


def parse_outcomes(raw: list[str]) -> dict[int, str]:
    outcomes: dict[int, str] = {}
    for entry in raw:
        piece, separator, outcome = entry.partition("=")
        if not separator or not piece.isdigit():
            raise ValidationError(f"outcome must look like PIECE_ID=OUTCOME, got {entry!r}")
        outcomes[int(piece)] = outcome
    return outcomes


def _load_unload(store: Store, args: argparse.Namespace) -> object:
    load = unload_load(store, args.load_id, actor=args.actor, outcomes=parse_outcomes(args.outcome))
    return load.to_dict()


def _kiln_profile(store: Store, args: argparse.Namespace) -> object:
    return set_profile(
        store,
        args.kiln_id,
        element_interval_firings=args.interval_firings,
        actor=args.actor,
        warn_percent=args.warn_percent,
        baseline_firings=args.baseline_firings,
    ).to_dict()


def _kiln_health(store: Store, args: argparse.Namespace) -> object:
    if args.kiln_id is not None:
        return kiln_health(store, args.kiln_id).to_dict()
    return [health.to_dict() for health in all_kiln_health(store)]


def _kiln_service(store: Store, args: argparse.Namespace) -> object:
    return record_service(
        store, args.kiln_id, kind=args.kind, actor=args.actor, notes=args.notes
    ).to_dict()


def _kiln_service_list(store: Store, args: argparse.Namespace) -> object:
    return [
        record.to_dict()
        for record in list_service_records(
            store, args.kiln_id, limit=args.limit, offset=args.offset
        )
    ]
