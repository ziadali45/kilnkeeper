"""Shared plumbing for CLI command modules.

Each command area (members, bookings, kiln loads, billing) lives in its own
module exposing ``register(subparsers)`` which adds its parsers and returns
a mapping of ``(command, subcommand)`` to handler. A handler receives the
open store and parsed arguments and returns a JSON-ready payload; all rules
stay in the domain modules.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Protocol

from kilnkeeper.errors import ValidationError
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


def add_page_args(parser: argparse.ArgumentParser) -> None:
    """Bounded list output: page through long histories explicitly."""
    parser.add_argument("--limit", type=int, help="max rows to return (default 200, max 1000)")
    parser.add_argument("--offset", type=int, default=0, help="rows to skip")


_GRAMS_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def parse_grams_to_mg(raw: str, *, field: str = "grams") -> int:
    """Parse decimal grams to exact milligrams; fractional mg refused."""
    text = raw.strip()
    if not _GRAMS_RE.match(text):
        raise ValidationError(f"{field} must be a plain decimal weight, got {raw!r}")
    try:
        milligrams = Decimal(text) * 1000
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise ValidationError(f"{field} is not a valid weight: {raw!r}") from exc
    if milligrams != milligrams.to_integral_value():
        raise ValidationError(f"{field} must not contain fractional milligrams: {raw!r}")
    return int(milligrams)
