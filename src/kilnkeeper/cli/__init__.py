"""Command-line interface: parse, call the domain, format, set exit code.

The CLI is deliberately thin and split by command area (see
:mod:`kilnkeeper.cli.common`). Every rule lives in the domain modules;
this package only translates arguments into domain calls and domain
results — or typed errors — into output and the documented exit statuses:
0 answered, 1 negative/partial answer, 2 unusable input or environment.
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from kilnkeeper import __version__
from kilnkeeper.cli import (
    backup_cmds,
    billing_cmds,
    booking_cmds,
    class_cmds,
    commission_cmds,
    exhibition_cmds,
    gift_cmds,
    glaze_cmds,
    kiln_cmds,
    member_cmds,
    membership_cmds,
    notify_cmds,
    payment_plan_cmds,
    piece_cmds,
    promo_cmds,
    purchase_cmds,
    queue_cmds,
    report_cmds,
    resource_cmds,
    series_cmds,
    shop_cmds,
    staff_cmds,
    storage_cmds,
    tool_cmds,
    transfer_cmds,
    waitlist_cmds,
)
from kilnkeeper.cli.common import HandlerMap
from kilnkeeper.config import resolve_config
from kilnkeeper.doctor import run_doctor
from kilnkeeper.error_tracking import capture_unexpected, init_error_tracking
from kilnkeeper.errors import EnvironmentError_, KilnkeeperError, ValidationError
from kilnkeeper.metrics import prometheus_metrics
from kilnkeeper.observability import configure_logging, log_event
from kilnkeeper.render import emit, emit_error
from kilnkeeper.stats import run_stats
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_instant

_COMMAND_MODULES = (
    member_cmds,
    resource_cmds,
    booking_cmds,
    piece_cmds,
    kiln_cmds,
    billing_cmds,
    membership_cmds,
    gift_cmds,
    glaze_cmds,
    waitlist_cmds,
    series_cmds,
    transfer_cmds,
    backup_cmds,
    report_cmds,
    class_cmds,
    shop_cmds,
    purchase_cmds,
    commission_cmds,
    exhibition_cmds,
    promo_cmds,
    queue_cmds,
    notify_cmds,
    staff_cmds,
    storage_cmds,
    tool_cmds,
    payment_plan_cmds,
)
_SUBCOMMAND_ATTRS = (
    "member_command",
    "resource_command",
    "booking_command",
    "piece_command",
    "program_command",
    "load_command",
    "billing_command",
    "plan_command",
    "membership_command",
    "material_command",
    "glaze_command",
    "waitlist_command",
    "series_command",
    "import_command",
    "export_command",
    "backup_command",
    "report_command",
    "instructor_command",
    "course_command",
    "class_command",
    "product_command",
    "listing_command",
    "shop_command",
    "kiln_command",
    "supplier_command",
    "po_command",
    "commission_command",
    "gift_command",
    "promo_command",
    "exhibition_command",
    "queue_command",
    "notify_command",
    "staff_command",
    "storage_command",
    "tool_command",
    "payment_plan_command",
)


def build_parser() -> tuple[argparse.ArgumentParser, HandlerMap]:
    parser = argparse.ArgumentParser(
        prog="kilnkeeper",
        description="Operations CLI for a community ceramics studio.",
    )
    parser.add_argument("--version", action="version", version=f"kilnkeeper {__version__}")
    parser.add_argument(
        "--db",
        default=None,
        help="path to the studio database (default: $KILNKEEPER_DB or kilnkeeper.db)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument("--log-level", default=None, help="DEBUG|INFO|WARNING|ERROR|CRITICAL")
    parser.add_argument("--log-format", default=None, help="text or json")
    parser.add_argument("--log-file", default=None, help="append logs here instead of stderr")
    parser.add_argument("--verbose", action="store_true", help="shorthand for --log-level INFO")
    parser.add_argument("--quiet", action="store_true", help="shorthand for --log-level ERROR")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the database if it does not exist")
    doctor = sub.add_parser(
        "doctor", aliases=["healthcheck"], help="report database health (read-only)"
    )
    doctor.add_argument("--stale-days", type=int, default=30)
    stats = sub.add_parser("stats", help="studio metrics report (read-only)")
    stats.add_argument("--from", dest="from_date", help="window start date YYYY-MM-DD")
    stats.add_argument("--to", dest="to_date", help="window end date YYYY-MM-DD (exclusive)")
    stats.add_argument("--as-of", help="ISO-8601 instant the window ends at")
    metrics = sub.add_parser("metrics", help="prometheus metrics exposition (read-only)")
    metrics.add_argument("--prometheus", action="store_true", help="emit Prometheus text format")

    handlers: HandlerMap = {
        ("init", None): _cmd_init,
        ("doctor", None): _cmd_doctor,
        ("stats", None): _cmd_stats,
        ("metrics", None): _cmd_metrics,
    }
    for module in _COMMAND_MODULES:
        handlers.update(module.register(sub))
    return parser, handlers


def _cmd_init(store: Store, args: argparse.Namespace) -> object:
    return {"database": str(store.path), "schema_version": store.schema_version()}


def _cmd_doctor(store: Store, args: argparse.Namespace) -> object:
    report = run_doctor(store, stale_days=args.stale_days)
    log_event(
        logging.INFO,
        "doctor.completed",
        status=report["status"],
        checks_failed=report["checks_failed"],
        checks_warned=report["checks_warned"],
    )
    report["_exit_status"] = 0 if report["status"] == "ok" else 1
    return report


def _cmd_stats(store: Store, args: argparse.Namespace) -> object:
    def parse_date(raw: str | None, field: str) -> date | None:
        if raw is None:
            return None
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise ValidationError(f"{field} must be a YYYY-MM-DD date, got {raw!r}") from exc

    report = run_stats(
        store,
        from_date=parse_date(args.from_date, "from"),
        to_date=parse_date(args.to_date, "to"),
        as_of=parse_instant(args.as_of, field="as-of") if args.as_of else None,
    )
    window = report["window"]
    assert isinstance(window, dict)
    days = (parse_instant(str(window["to"])) - parse_instant(str(window["from"]))).days
    log_event(logging.DEBUG, "stats.reported", window_days=days)
    return report


def _subcommand(args: argparse.Namespace) -> str | None:
    for attr in _SUBCOMMAND_ATTRS:
        value = getattr(args, attr, None)
        if value is not None:
            return str(value)
    return None


def _log_level_flag(args: argparse.Namespace) -> str | None:
    chosen = [
        name
        for name, present in (
            ("--log-level", args.log_level is not None),
            ("--verbose", args.verbose),
            ("--quiet", args.quiet),
        )
        if present
    ]
    if len(chosen) > 1:
        raise ValidationError(f"conflicting verbosity flags: {', '.join(chosen)}")
    if args.verbose:
        return "INFO"
    if args.quiet:
        return "ERROR"
    return str(args.log_level) if args.log_level is not None else None


def main(argv: Sequence[str] | None = None) -> int:
    parser, handlers = build_parser()
    args = parser.parse_args(argv)
    if args.command == "healthcheck":
        args.command = "doctor"
    handler = handlers.get((args.command, _subcommand(args)))
    if handler is None:  # pragma: no cover - argparse restricts choices
        parser.error(f"unknown command: {args.command}")
    started = time.monotonic()
    command = str(args.command)
    subcommand = _subcommand(args) or ""
    try:
        config = resolve_config(
            db=args.db,
            log_level=_log_level_flag(args),
            log_format=args.log_format,
            log_file=args.log_file,
            environ=os.environ,
        )
        configure_logging(config)
        init_error_tracking()
        log_event(logging.DEBUG, "command.started", command=command, subcommand=subcommand)
        existed = Path(config.db_path).exists()
        # Backup verify/restore must not hold the target database open:
        # verify is read-only against the backup file, and restore
        # atomically swaps the target. They receive a placeholder
        # store and the resolved --db path instead.
        detached = args.command == "backup" and _subcommand(args) in ("verify", "restore")
        args._db_path = config.db_path
        store = (
            Store.open(":memory:", create=True)
            if detached
            else Store.open(
                config.db_path,
                create=args.command == "init",
                migrate=args.command not in ("doctor", "stats", "metrics", "report"),
            )
        )
        try:
            log_event(
                logging.DEBUG,
                "database.opened",
                schema_version=store.schema_version(),
                created=not existed,
            )
            if store.applied_on_open:
                log_event(
                    logging.INFO,
                    "database.migrated",
                    from_version=store.applied_on_open[0] - 1,
                    to_version=store.applied_on_open[-1],
                )
            payload = handler(store, args)
        finally:
            store.close()
    except KilnkeeperError as error:
        # INFO, not WARNING: at the default level stderr must carry
        # only the error payload, which scripts parse as JSON.
        log_event(
            logging.INFO,
            "command.failed",
            command=command,
            subcommand=subcommand,
            error_code=error.code,
            exit_status=error.exit_status,
        )
        emit_error(error.to_dict(), as_json=args.json)
        return error.exit_status
    except Exception as error:  # unexpected: report, then re-raise honestly
        if isinstance(error, (sqlite3.Error, OverflowError)):
            wrapped = EnvironmentError_(f"database error: {error}")
            log_event(
                logging.INFO,
                "command.failed",
                command=command,
                subcommand=subcommand,
                error_code=wrapped.code,
                exit_status=wrapped.exit_status,
            )
            emit_error(wrapped.to_dict(), as_json=args.json)
            return wrapped.exit_status
        capture_unexpected(error, command=command, subcommand=subcommand)
        log_event(
            logging.ERROR,
            "command.crashed",
            command=command,
            subcommand=subcommand,
            error_code=type(error).__name__,
            exit_status=2,
        )
        raise
    exit_status = 0
    if isinstance(payload, dict) and "_exit_status" in payload:
        exit_status = int(payload.pop("_exit_status"))
    if isinstance(payload, dict) and "_stdout" in payload:
        # The stream itself is the answer (export --out -); no summary.
        sys.stdout.write(str(payload.pop("_stdout")))
    else:
        emit(payload, as_json=args.json)
    log_event(
        logging.INFO,
        "command.finished",
        command=command,
        subcommand=subcommand,
        exit_status=exit_status,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return exit_status


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())


def _cmd_metrics(store: Store, args: argparse.Namespace) -> object:
    if not args.prometheus:
        raise ValidationError("metrics needs --prometheus (the only exposition format)")
    log_event(logging.DEBUG, "metrics.reported", format="prometheus")
    return {"_stdout": prometheus_metrics(store)}
