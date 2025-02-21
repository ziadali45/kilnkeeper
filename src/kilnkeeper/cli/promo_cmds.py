"""Promotion commands: rule CRUD and read-only price checks."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timezone

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.errors import ValidationError
from kilnkeeper.money import parse_cents
from kilnkeeper.pricing import BasketLine, evaluate_promos
from kilnkeeper.promos import (
    SCOPES,
    STATUSES,
    PromoTarget,
    create_rule,
    find_rule_by_code,
    get_rule,
    list_rules,
    set_rule_status,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import now_utc, parse_date


def _instant(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    return datetime.combine(date.fromisoformat(parse_date(raw)), time.min, tzinfo=timezone.utc)


def register(sub: SubParsers) -> HandlerMap:
    promo = sub.add_parser("promo", help="manage promotions")
    commands = promo.add_subparsers(dest="promo_command", required=True)

    add = commands.add_parser("add", help="create a promotion rule")
    add.add_argument("--name", required=True)
    add.add_argument("--code")
    add.add_argument("--percent", type=int)
    add.add_argument("--amount", help="fixed decimal amount")
    add.add_argument("--cap", help="max discount decimal amount")
    add.add_argument("--min-subtotal", default="0")
    add.add_argument("--scope", choices=SCOPES, default="any")
    add.add_argument("--starts-on")
    add.add_argument("--ends-on")
    add.add_argument("--usage-limit", type=int)
    add.add_argument("--per-member-limit", type=int)
    add.add_argument("--stack-group", default="default")
    add.add_argument("--exclusive", action="store_true")
    add.add_argument("--no-manual", action="store_true")
    add.add_argument("--bearer", choices=("studio", "maker"), default="studio")
    add.add_argument("--includes-consignment", action="store_true")
    add.add_argument("--requires-membership", action="store_true")
    add.add_argument("--first-purchase-only", action="store_true")
    add.add_argument("--priority", type=int, default=100)
    add.add_argument("--product", type=int, action="append", default=[])
    add.add_argument("--plan", type=int, action="append", default=[])
    add.add_argument("--resource-kind", action="append", default=[])
    add_actor(add)

    listing = commands.add_parser("list", help="list promotion rules")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--scope", choices=SCOPES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one rule")
    show.add_argument("rule_id", type=int)

    for name in ("pause", "resume", "retire"):
        parser = commands.add_parser(name, help=f"{name} a rule")
        parser.add_argument("rule_id", type=int)
        add_actor(parser)

    check = commands.add_parser("check", help="read-only quote; consumes no usage")
    check.add_argument("--code", action="append", default=[])
    check.add_argument("--scope", choices=SCOPES, default="shop")
    check.add_argument("--subtotal", required=True, help="decimal basket subtotal")
    check.add_argument("--member", type=int)

    return {
        ("promo", "add"): _add,
        ("promo", "list"): _list,
        ("promo", "show"): _show,
        ("promo", "pause"): _pause,
        ("promo", "resume"): _resume,
        ("promo", "retire"): _retire,
        ("promo", "check"): _check,
    }


def _add(store: Store, args: argparse.Namespace) -> object:
    targets = [PromoTarget("product", item, None) for item in args.product]
    targets += [PromoTarget("plan", item, None) for item in args.plan]
    targets += [PromoTarget("resource_kind", None, item) for item in args.resource_kind]
    return create_rule(
        store,
        name=args.name,
        actor=args.actor,
        code=args.code,
        percent=args.percent,
        amount_cents=parse_cents(args.amount) if args.amount else None,
        cap_cents=parse_cents(args.cap) if args.cap else None,
        min_subtotal_cents=parse_cents(args.min_subtotal),
        scope=args.scope,
        starts_at=_instant(args.starts_on),
        ends_at=_instant(args.ends_on),
        usage_limit=args.usage_limit,
        per_member_limit=args.per_member_limit,
        stack_group=args.stack_group,
        exclusive=args.exclusive,
        combinable_with_manual=not args.no_manual,
        discount_bearer=args.bearer,
        includes_consignment=args.includes_consignment,
        requires_membership=args.requires_membership,
        first_purchase_only=args.first_purchase_only,
        priority=args.priority,
        targets=targets,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        rule.to_dict()
        for rule in list_rules(
            store, status=args.status, scope=args.scope, limit=args.limit, offset=args.offset
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    return get_rule(store, args.rule_id).to_dict()


def _pause(store: Store, args: argparse.Namespace) -> object:
    return set_rule_status(store, args.rule_id, "paused", actor=args.actor).to_dict()


def _resume(store: Store, args: argparse.Namespace) -> object:
    return set_rule_status(store, args.rule_id, "active", actor=args.actor).to_dict()


def _retire(store: Store, args: argparse.Namespace) -> object:
    return set_rule_status(store, args.rule_id, "retired", actor=args.actor).to_dict()


def _check(store: Store, args: argparse.Namespace) -> object:
    rules = []
    for code in args.code:
        rule = find_rule_by_code(store, code)
        if rule is None:
            raise ValidationError(f"no promo rule with code {code!r}")
        rules.append(rule)
    if not rules:
        rules = [rule for rule in list_rules(store, status="active", limit=1000) if not rule.code]
    subtotal = parse_cents(args.subtotal)
    priced = evaluate_promos(rules, [BasketLine("basket", args.scope, subtotal)], now=now_utc())
    discount = sum(item.discount_cents for item in priced)
    return {
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "total_cents": subtotal - discount,
        "applications": [
            {
                "promo_rule_id": item.rule.id,
                "name": item.rule.name,
                "code": item.rule.code,
                "base_cents": item.base_cents,
                "discount_cents": item.discount_cents,
            }
            for item in priced
        ],
        "note": "read-only quote; no usage consumed",
    }
