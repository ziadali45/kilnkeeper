"""Import/export commands for members, pieces and staff (CSV + JSON)."""

from __future__ import annotations

import argparse
from pathlib import Path

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor
from kilnkeeper.errors import EnvironmentError_, ValidationError
from kilnkeeper.exporting import export_records, infer_format
from kilnkeeper.importing import DUPLICATE_POLICIES, PIECE_DUPLICATE_POLICIES, import_rows
from kilnkeeper.store import Store
from kilnkeeper.transfer import FORMATS, KINDS, parse_transfer


def register(sub: SubParsers) -> HandlerMap:
    importing = sub.add_parser("import", help="import members, pieces or staff from a file")
    import_commands = importing.add_subparsers(dest="import_command", required=True)
    for kind in KINDS:
        command = import_commands.add_parser(kind, help=f"import {kind} from CSV or JSON")
        command.add_argument("--file", required=True, help="path to the transfer file")
        command.add_argument("--format", choices=FORMATS, help="default: infer from extension")
        command.add_argument("--atomic", action="store_true", help="roll back all on any failure")
        command.add_argument("--dry-run", action="store_true", help="validate without writing")
        policies = PIECE_DUPLICATE_POLICIES if kind == "pieces" else DUPLICATE_POLICIES
        command.add_argument("--on-duplicate", choices=policies, default="error")
        add_actor(command)

    exporting = sub.add_parser("export", help="export members, pieces or staff to a file")
    export_commands = exporting.add_subparsers(dest="export_command", required=True)
    for kind in KINDS:
        command = export_commands.add_parser(kind, help=f"export {kind} to CSV or JSON")
        command.add_argument("--out", required=True, help="destination path, or - for stdout")
        command.add_argument("--format", choices=FORMATS, help="default: infer from extension")
        command.add_argument("--force", action="store_true", help="overwrite an existing file")
        add_actor(command)

    return {
        ("import", "members"): _import_members,
        ("import", "pieces"): _import_pieces,
        ("import", "staff"): _import_staff,
        ("export", "members"): _export_members,
        ("export", "pieces"): _export_pieces,
        ("export", "staff"): _export_staff,
    }


def _import(store: Store, args: argparse.Namespace, kind: str) -> object:
    # The whole file is read and parsed before any transaction opens,
    # so a malformed file never leaves a half-open write lock.
    try:
        text = Path(args.file).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise EnvironmentError_(f"cannot read transfer file: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValidationError(f"transfer file is not valid UTF-8: {exc}") from exc
    rows = parse_transfer(text, kind, infer_format(args.file, args.format))
    if not rows:
        raise ValidationError("transfer file contains no data rows")
    result = import_rows(
        store,
        kind,
        rows,
        actor=args.actor,
        on_duplicate=getattr(args, "on_duplicate", "error"),
        atomic=args.atomic,
        dry_run=args.dry_run,
    )
    return result.to_dict()


def _import_members(store: Store, args: argparse.Namespace) -> object:
    return _import(store, args, "members")


def _import_pieces(store: Store, args: argparse.Namespace) -> object:
    return _import(store, args, "pieces")


def _import_staff(store: Store, args: argparse.Namespace) -> object:
    return _import(store, args, "staff")


def _export(store: Store, args: argparse.Namespace, kind: str) -> object:
    if args.out == "-" and args.json:
        raise ValidationError(
            "export to stdout cannot be combined with --json; the stream is the export"
        )
    return export_records(
        store,
        kind,
        destination=args.out,
        actor=args.actor,
        file_format=args.format,
        force=args.force,
    )


def _export_members(store: Store, args: argparse.Namespace) -> object:
    return _export(store, args, "members")


def _export_pieces(store: Store, args: argparse.Namespace) -> object:
    return _export(store, args, "pieces")


def _export_staff(store: Store, args: argparse.Namespace) -> object:
    return _export(store, args, "staff")
