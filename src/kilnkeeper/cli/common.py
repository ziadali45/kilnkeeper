"""Shared plumbing for CLI command modules.

Each command area (members, bookings, kiln loads, billing) lives in its own
module exposing ``register(subparsers)`` which adds its parsers and returns
a mapping of ``(command, subcommand)`` to handler. A handler receives the
open store and parsed arguments and returns a JSON-ready payload; all rules
stay in the domain modules.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Protocol

from kilnkeeper.store import Store

Handler = Callable[[Store, argparse.Namespace], object]
HandlerMap = dict[tuple[str, str | None], Handler]


class SubParsers(Protocol):
    """The slice of argparse's subparsers action command modules use."""

    def add_parser(
        self, name: str, *, help: str
    ) -> argparse.ArgumentParser: ...  # pragma: no cover - protocol declaration


def add_actor(parser: argparse.ArgumentParser) -> None:
    """Every mutation names its actor for the audit trail."""
    parser.add_argument("--actor", required=True, help="who is performing this change")
