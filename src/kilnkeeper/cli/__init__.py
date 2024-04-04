"""Command-line interface: parse, call the domain, format, set exit code.

The CLI is deliberately thin and split by command area (see
:mod:`kilnkeeper.cli.common`). Every rule lives in the domain modules;
this package only translates arguments into domain calls and domain
results — or typed errors — into output and the documented exit statuses:
0 answered, 1 negative/partial answer, 2 unusable input or environment.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence

from kilnkeeper import __version__
from kilnkeeper.cli import (
    billing_cmds,
    booking_cmds,
    glaze_cmds,
    kiln_cmds,
    member_cmds,
    membership_cmds,
    piece_cmds,
    resource_cmds,
)
from kilnkeeper.cli.common import HandlerMap
from kilnkeeper.config import resolve_config
from kilnkeeper.errors import EnvironmentError_, KilnkeeperError
from kilnkeeper.render import emit, emit_error
from kilnkeeper.store import Store

_COMMAND_MODULES = (
    member_cmds,
    resource_cmds,
    booking_cmds,
    piece_cmds,
    kiln_cmds,
    billing_cmds,
    membership_cmds,
    glaze_cmds,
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
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the database if it does not exist")

    handlers: HandlerMap = {("init", None): _cmd_init}
    for module in _COMMAND_MODULES:
        handlers.update(module.register(sub))
    return parser, handlers


def _cmd_init(store: Store, args: argparse.Namespace) -> object:
    return {"database": str(store.path), "schema_version": store.schema_version()}


def _subcommand(args: argparse.Namespace) -> str | None:
    for attr in _SUBCOMMAND_ATTRS:
        value = getattr(args, attr, None)
        if value is not None:
            return str(value)
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser, handlers = build_parser()
    args = parser.parse_args(argv)
    handler = handlers.get((args.command, _subcommand(args)))
    if handler is None:  # pragma: no cover - argparse restricts choices
        parser.error(f"unknown command: {args.command}")
    try:
        config = resolve_config(db=args.db, environ=os.environ)
        store = Store.open(config.db_path, create=args.command == "init")
        try:
            payload = handler(store, args)
        finally:
            store.close()
    except KilnkeeperError as error:
        emit_error(error.to_dict(), as_json=args.json)
        return error.exit_status
    except (sqlite3.Error, OverflowError) as error:
        # A locked/corrupt database or an unbindable integer is an
        # environment failure (exit 2), never a traceback.
        wrapped = EnvironmentError_(f"database error: {error}")
        emit_error(wrapped.to_dict(), as_json=args.json)
        return wrapped.exit_status
    emit(payload, as_json=args.json)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
