"""Backup commands: create, verify, restore."""

from __future__ import annotations

import argparse
from pathlib import Path

from kilnkeeper.backup import create_backup, restore_backup, verify_backup
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    backup = sub.add_parser("backup", help="back up, verify and restore the database")
    commands = backup.add_subparsers(dest="backup_command", required=True)

    create = commands.add_parser("create", help="snapshot the database with a manifest")
    create.add_argument("--out", required=True, help="destination backup path")
    create.add_argument("--force", action="store_true", help="overwrite an existing backup")
    add_actor(create)

    verify = commands.add_parser("verify", help="verify a backup read-only")
    verify.add_argument("path", help="backup file to verify")
    verify.add_argument("--manifest", help="manifest path (default: <path>.manifest.json)")
    verify.add_argument(
        "--no-manifest",
        action="store_true",
        help="check the database only; checksum is reported unverified",
    )

    restore = commands.add_parser("restore", help="restore a backup into the --db path")
    restore.add_argument("path", help="backup file to restore")
    restore.add_argument(
        "--force",
        action="store_true",
        help="restore over a live database (safety backup taken first)",
    )
    add_actor(restore)

    return {
        ("backup", "create"): _create,
        ("backup", "verify"): _verify,
        ("backup", "restore"): _restore,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    return create_backup(store, Path(args.out), actor=args.actor, force=args.force)


def _verify(store: Store, args: argparse.Namespace) -> object:
    return verify_backup(
        Path(args.path),
        manifest_path=Path(args.manifest) if args.manifest else None,
        no_manifest=args.no_manifest,
    )


def _restore(store: Store, args: argparse.Namespace) -> object:
    # The CLI main flow does not hold the target open for restore;
    # args._db_path carries the --db target to swap into.
    return restore_backup(
        Path(args.path),
        Path(args._db_path),
        actor=args.actor,
        force=args.force,
    )
