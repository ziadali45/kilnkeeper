"""Glaze batch and application commands.

Batch commands share the ``glaze`` command group registered in
:mod:`kilnkeeper.cli.glaze_cmds`; this module registers its own
``glaze`` parser group for batch/application subcommands, so handler
keys stay ``("glaze", <subcommand>)``.
"""

from __future__ import annotations

import argparse
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from kilnkeeper.batch_ledger import (
    add_water,
    adjust_batch_volume,
    discard_batch,
    extend_batch_expiry,
    waste_batch_volume,
)
from kilnkeeper.batches import BATCH_STATUSES, batch_events, get_batch, list_batches, mix_batch
from kilnkeeper.cli.common import (
    HandlerMap,
    SubParsers,
    add_actor,
    add_page_args,
    parse_grams_to_mg,
)
from kilnkeeper.errors import ValidationError
from kilnkeeper.glazing import METHODS, apply_glaze, list_applications, void_application
from kilnkeeper.store import Store

_SG_RE = re.compile(r"^\d+(?:\.\d+)?$")


def parse_specific_gravity(raw: str | None) -> int | None:
    """Parse a decimal specific gravity like ``1.450`` to milli-units."""
    if raw is None:
        return None
    text = raw.strip()
    if not _SG_RE.match(text):
        raise ValidationError(f"specific gravity must be a plain decimal, got {raw!r}")
    try:
        milli = Decimal(text) * 1000
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise ValidationError(f"specific gravity is not valid: {raw!r}") from exc
    if milli != milli.to_integral_value():
        raise ValidationError(f"specific gravity must not exceed 3 decimals: {raw!r}")
    return int(milli)


def parse_date(raw: str | None, *, field: str = "date") -> date | None:
    if raw is None:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValidationError(f"{field} must be an ISO date, got {raw!r}") from exc


def register_into(commands: SubParsers) -> HandlerMap:
    """Add batch/application subcommands to the shared ``glaze`` group."""

    mix = commands.add_parser("mix", help="mix a batch from a recipe version")
    mix.add_argument("recipe_id", type=int)
    mix.add_argument("--dry-grams", required=True)
    mix.add_argument("--water-ml", type=int, default=0)
    mix.add_argument("--volume-ml", type=int, required=True)
    mix.add_argument("--specific-gravity")
    mix.add_argument("--expires-on")
    mix.add_argument(
        "--allow-superseded",
        action="store_true",
        help="mix a superseded recipe version anyway (audited)",
    )
    mix.add_argument(
        "--allow-retired-materials",
        action="store_true",
        help="use up retired material stock anyway (audited)",
    )
    mix.add_argument("--request-id", help="idempotency key; a retry returns the same batch")
    add_actor(mix)

    batch_list = commands.add_parser("batch-list", help="list glaze batches")
    batch_list.add_argument("--status", choices=BATCH_STATUSES)
    add_page_args(batch_list)

    batch_show = commands.add_parser("batch-show", help="show a batch and its volume events")
    batch_show.add_argument("batch_id", type=int)
    add_page_args(batch_show)

    water = commands.add_parser("batch-water", help="top a batch up with water")
    water.add_argument("batch_id", type=int)
    water.add_argument("--ml", type=int, required=True)
    water.add_argument("--specific-gravity")
    water.add_argument("--note", default="")
    add_actor(water)

    adjust = commands.add_parser("batch-adjust", help="correct volume to a measurement")
    adjust.add_argument("batch_id", type=int)
    adjust.add_argument("--measured-ml", type=int, required=True)
    adjust.add_argument("--note", required=True)
    add_actor(adjust)

    waste = commands.add_parser("batch-waste", help="write off spilled/contaminated glaze")
    waste.add_argument("batch_id", type=int)
    waste.add_argument("--ml", type=int, required=True)
    waste.add_argument("--note", required=True)
    add_actor(waste)

    discard = commands.add_parser("batch-discard", help="discard a batch with a reason")
    discard.add_argument("batch_id", type=int)
    discard.add_argument("--reason", required=True)
    add_actor(discard)

    extend = commands.add_parser("batch-extend-expiry", help="extend a batch expiry")
    extend.add_argument("batch_id", type=int)
    extend.add_argument("--expires-on", required=True)
    extend.add_argument("--note", required=True)
    add_actor(extend)

    apply_cmd = commands.add_parser("apply", help="apply glaze to a bisque-fired piece")
    apply_cmd.add_argument("--piece", type=int, required=True)
    apply_cmd.add_argument("--batch", type=int, required=True)
    apply_cmd.add_argument("--ml", type=int, required=True)
    apply_cmd.add_argument("--coats", type=int, default=1)
    apply_cmd.add_argument("--method", choices=METHODS, default="dip")
    apply_cmd.add_argument(
        "--request-id", help="idempotency key; a retry returns the same application"
    )
    add_actor(apply_cmd)

    applications = commands.add_parser("applications", help="list glaze applications")
    applications.add_argument("--piece", type=int)
    applications.add_argument("--batch", type=int)
    applications.add_argument("--include-voided", action="store_true")
    add_page_args(applications)

    void = commands.add_parser("void-application", help="void a mis-recorded application")
    void.add_argument("application_id", type=int)
    void.add_argument("--reason", required=True)
    add_actor(void)

    return {
        ("glaze", "mix"): _mix,
        ("glaze", "batch-list"): _batch_list,
        ("glaze", "batch-show"): _batch_show,
        ("glaze", "batch-water"): _batch_water,
        ("glaze", "batch-adjust"): _batch_adjust,
        ("glaze", "batch-waste"): _batch_waste,
        ("glaze", "batch-discard"): _batch_discard,
        ("glaze", "batch-extend-expiry"): _batch_extend_expiry,
        ("glaze", "apply"): _apply,
        ("glaze", "applications"): _applications,
        ("glaze", "void-application"): _void_application,
    }


def _mix(store: Store, args: argparse.Namespace) -> object:
    batch = mix_batch(
        store,
        args.recipe_id,
        dry_weight_mg=parse_grams_to_mg(args.dry_grams, field="dry grams"),
        water_ml=args.water_ml,
        initial_volume_ml=args.volume_ml,
        actor=args.actor,
        specific_gravity_milli=parse_specific_gravity(args.specific_gravity),
        expires_on=parse_date(args.expires_on, field="expires-on"),
        allow_superseded=args.allow_superseded,
        allow_retired_materials=args.allow_retired_materials,
        request_id=args.request_id,
    )
    return batch.to_dict()


def _batch_list(store: Store, args: argparse.Namespace) -> object:
    batches = list_batches(store, status=args.status, limit=args.limit, offset=args.offset)
    return [batch.to_dict() for batch in batches]


def _batch_show(store: Store, args: argparse.Namespace) -> object:
    batch = get_batch(store, args.batch_id)
    return {
        "batch": batch.to_dict(),
        "events": [
            event.to_dict()
            for event in batch_events(store, batch.id, limit=args.limit, offset=args.offset)
        ],
    }


def _batch_water(store: Store, args: argparse.Namespace) -> object:
    batch = add_water(
        store,
        args.batch_id,
        volume_ml=args.ml,
        actor=args.actor,
        specific_gravity_milli=parse_specific_gravity(args.specific_gravity),
        note=args.note,
    )
    return batch.to_dict()


def _batch_adjust(store: Store, args: argparse.Namespace) -> object:
    batch = adjust_batch_volume(
        store, args.batch_id, measured_ml=args.measured_ml, note=args.note, actor=args.actor
    )
    return batch.to_dict()


def _batch_waste(store: Store, args: argparse.Namespace) -> object:
    batch = waste_batch_volume(
        store, args.batch_id, volume_ml=args.ml, note=args.note, actor=args.actor
    )
    return batch.to_dict()


def _batch_discard(store: Store, args: argparse.Namespace) -> object:
    return discard_batch(store, args.batch_id, reason=args.reason, actor=args.actor).to_dict()


def _batch_extend_expiry(store: Store, args: argparse.Namespace) -> object:
    expires_on = parse_date(args.expires_on, field="expires-on")
    assert expires_on is not None  # required argument, parsed above
    batch = extend_batch_expiry(
        store, args.batch_id, expires_on=expires_on, note=args.note, actor=args.actor
    )
    return batch.to_dict()


def _apply(store: Store, args: argparse.Namespace) -> object:
    application = apply_glaze(
        store,
        piece_id=args.piece,
        batch_id=args.batch,
        volume_ml=args.ml,
        coats=args.coats,
        method=args.method,
        actor=args.actor,
        request_id=args.request_id,
    )
    return application.to_dict()


def _applications(store: Store, args: argparse.Namespace) -> object:
    return [
        application.to_dict()
        for application in list_applications(
            store,
            piece_id=args.piece,
            batch_id=args.batch,
            include_voided=args.include_voided,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _void_application(store: Store, args: argparse.Namespace) -> object:
    return void_application(
        store, args.application_id, actor=args.actor, reason=args.reason
    ).to_dict()
