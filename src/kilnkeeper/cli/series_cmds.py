"""Series commands: create, list, show, skip, move, cancel."""

from __future__ import annotations

import argparse
from datetime import datetime

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.errors import ValidationError
from kilnkeeper.recurrence import count_until, validate_typed_anchor
from kilnkeeper.series import STATUSES, create_series, list_series
from kilnkeeper.series_ops import (
    cancel_series,
    derived_status,
    move_occurrence,
    show_series,
    skip_occurrence,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_window


def register(sub: SubParsers) -> HandlerMap:
    series = sub.add_parser("series", help="recurring weekly bookings")
    commands = series.add_subparsers(dest="series_command", required=True)

    create = commands.add_parser("create", help="create a weekly booking series")
    create.add_argument("--member", type=int, required=True)
    create.add_argument("--resource", type=int, required=True)
    create.add_argument("--start", required=True, help="first start, ISO-8601 with timezone")
    create.add_argument("--end", required=True, help="first end, ISO-8601 with timezone")
    create.add_argument("--timezone", required=True, help="IANA timezone for wall-clock repeats")
    span = create.add_mutually_exclusive_group(required=True)
    span.add_argument("--count", type=int, help="number of occurrences (1-52)")
    span.add_argument("--until", help="last occurrence local date, YYYY-MM-DD")
    create.add_argument("--interval-weeks", type=int, default=1)
    create.add_argument("--quantity", type=int, default=1)
    create.add_argument("--request-id", help="idempotency key for safe retries")
    create.add_argument(
        "--allow-partial",
        action="store_true",
        help="create what fits and report skipped dates (exit 1)",
    )
    add_actor(create)

    listing = commands.add_parser("list", help="list booking series")
    listing.add_argument("--member", type=int)
    listing.add_argument("--resource", type=int)
    listing.add_argument("--status", choices=STATUSES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show a series with occurrences and exceptions")
    show.add_argument("series_id", type=int)

    skip = commands.add_parser("skip", help="skip one occurrence date")
    skip.add_argument("series_id", type=int)
    skip.add_argument("--date", required=True, help="occurrence local date, YYYY-MM-DD")
    skip.add_argument("--waive-fee", action="store_true", help="waive the cancellation fee")
    add_actor(skip)

    move = commands.add_parser("move", help="move one occurrence to a new window")
    move.add_argument("series_id", type=int)
    move.add_argument("--date", required=True, help="occurrence local date, YYYY-MM-DD")
    move.add_argument("--start", required=True, help="new start, ISO-8601 with timezone")
    move.add_argument("--end", required=True, help="new end, ISO-8601 with timezone")
    add_actor(move)

    cancel = commands.add_parser("cancel", help="cancel future occurrences of a series")
    cancel.add_argument("series_id", type=int)
    cancel.add_argument("--waive-fees", action="store_true", help="waive cancellation fees")
    add_actor(cancel)

    return {
        ("series", "create"): _create,
        ("series", "list"): _list,
        ("series", "show"): _show,
        ("series", "skip"): _skip,
        ("series", "move"): _move,
        ("series", "cancel"): _cancel,
    }


def _create(store: Store, args: argparse.Namespace) -> object:
    try:
        typed_start = datetime.fromisoformat(args.start.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValidationError(f"start must be ISO-8601, got {args.start!r}") from exc
    validate_typed_anchor(typed_start, args.timezone)
    window = parse_window(args.start, args.end)
    if args.count is not None:
        count = args.count
    else:
        if not isinstance(args.until, str) or len(args.until) != 10:
            raise ValidationError("--until must be a local date, YYYY-MM-DD")
        count = count_until(
            window.start,
            timezone_name=args.timezone,
            interval_weeks=args.interval_weeks,
            until_date=args.until,
            duration_minutes=window.minutes,
        )
    result = create_series(
        store,
        member_id=args.member,
        resource_id=args.resource,
        first_window=window,
        timezone_name=args.timezone,
        count=count,
        interval_weeks=args.interval_weeks,
        quantity=args.quantity,
        request_id=args.request_id,
        allow_partial=args.allow_partial,
        actor=args.actor,
    )
    return result.to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    rows = list_series(
        store,
        member_id=args.member,
        resource_id=args.resource,
        status=args.status,
        limit=args.limit,
        offset=args.offset,
    )
    payloads = []
    for row in rows:
        payload = row.to_dict()
        payload["status"] = derived_status(store, row)
        payloads.append(payload)
    return payloads


def _show(store: Store, args: argparse.Namespace) -> object:
    return show_series(store, args.series_id)


def _skip(store: Store, args: argparse.Namespace) -> object:
    return skip_occurrence(
        store, args.series_id, args.date, actor=args.actor, waive_fee=args.waive_fee
    ).to_dict()


def _move(store: Store, args: argparse.Namespace) -> object:
    return move_occurrence(
        store,
        args.series_id,
        args.date,
        new_window=parse_window(args.start, args.end),
        actor=args.actor,
    ).to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_series(
        store, args.series_id, actor=args.actor, waive_fees=args.waive_fees
    ).to_dict()
