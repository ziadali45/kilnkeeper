"""Supplier and purchase-order commands."""

from __future__ import annotations

import argparse

from kilnkeeper.cli.common import (
    HandlerMap,
    SubParsers,
    add_actor,
    add_page_args,
    parse_grams_to_mg,
)
from kilnkeeper.money import parse_cents
from kilnkeeper.store import Store
from kilnkeeper.suppliers import (
    STATUSES as SUPPLIER_STATUSES,
)
from kilnkeeper.suppliers import (
    create_supplier,
    deactivate_supplier,
    get_supplier,
    list_quotes,
    list_suppliers,
    price_history,
    reactivate_supplier,
    record_quote,
    update_supplier,
)


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(_register_suppliers(sub))
    return handlers


def _register_suppliers(sub: SubParsers) -> HandlerMap:
    supplier = sub.add_parser("supplier", help="material suppliers and price quotes")
    commands = supplier.add_subparsers(dest="supplier_command", required=True)

    add = commands.add_parser("add", help="create a supplier")
    add.add_argument("--name", required=True)
    add.add_argument("--contact", default="")
    add.add_argument("--email")
    add.add_argument("--phone", default="")
    add.add_argument("--lead-time-days", type=int, default=0)
    add.add_argument("--payment-terms-days", type=int, default=0)
    add.add_argument("--notes", default="")
    add_actor(add)

    listing = commands.add_parser("list", help="list suppliers")
    listing.add_argument("--status", choices=SUPPLIER_STATUSES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one supplier")
    show.add_argument("supplier_id", type=int)

    update = commands.add_parser("update", help="update supplier details")
    update.add_argument("supplier_id", type=int)
    update.add_argument("--name")
    update.add_argument("--contact")
    update.add_argument("--email")
    update.add_argument("--phone")
    update.add_argument("--lead-time-days", type=int)
    update.add_argument("--payment-terms-days", type=int)
    update.add_argument("--notes")
    add_actor(update)

    deactivate = commands.add_parser("deactivate", help="deactivate a supplier")
    deactivate.add_argument("supplier_id", type=int)
    add_actor(deactivate)

    reactivate = commands.add_parser("reactivate", help="reactivate a supplier")
    reactivate.add_argument("supplier_id", type=int)
    add_actor(reactivate)

    quote = commands.add_parser("quote", help="record a price quote (cents per kg via --price)")
    quote.add_argument("supplier_id", type=int)
    quote.add_argument("--material", type=int, required=True)
    quote.add_argument("--price", required=True, help="price per kilogram, e.g. 1.20")
    quote.add_argument("--min-grams")
    quote.add_argument("--quoted-on")
    quote.add_argument("--expires-on")
    quote.add_argument("--note", default="")
    add_actor(quote)

    quotes = commands.add_parser("quotes", help="list price quotes")
    quotes.add_argument("--supplier", type=int)
    quotes.add_argument("--material", type=int)
    add_page_args(quotes)

    prices = commands.add_parser("prices", help="price history for a material")
    prices.add_argument("--material", type=int, required=True)
    prices.add_argument("--supplier", type=int)

    return {
        ("supplier", "add"): _supplier_add,
        ("supplier", "list"): _supplier_list,
        ("supplier", "show"): _supplier_show,
        ("supplier", "update"): _supplier_update,
        ("supplier", "deactivate"): _supplier_deactivate,
        ("supplier", "reactivate"): _supplier_reactivate,
        ("supplier", "quote"): _supplier_quote,
        ("supplier", "quotes"): _supplier_quotes,
        ("supplier", "prices"): _supplier_prices,
    }


def _supplier_add(store: Store, args: argparse.Namespace) -> object:
    return create_supplier(
        store,
        name=args.name,
        actor=args.actor,
        contact_name=args.contact,
        email=args.email,
        phone=args.phone,
        lead_time_days=args.lead_time_days,
        payment_terms_days=args.payment_terms_days,
        notes=args.notes,
    ).to_dict()


def _supplier_list(store: Store, args: argparse.Namespace) -> object:
    return [
        supplier.to_dict()
        for supplier in list_suppliers(
            store, status=args.status, limit=args.limit, offset=args.offset
        )
    ]


def _supplier_show(store: Store, args: argparse.Namespace) -> object:
    return get_supplier(store, args.supplier_id).to_dict()


def _supplier_update(store: Store, args: argparse.Namespace) -> object:
    return update_supplier(
        store,
        args.supplier_id,
        actor=args.actor,
        name=args.name,
        contact_name=args.contact,
        email=args.email,
        phone=args.phone,
        lead_time_days=args.lead_time_days,
        payment_terms_days=args.payment_terms_days,
        notes=args.notes,
    ).to_dict()


def _supplier_deactivate(store: Store, args: argparse.Namespace) -> object:
    return deactivate_supplier(store, args.supplier_id, actor=args.actor).to_dict()


def _supplier_reactivate(store: Store, args: argparse.Namespace) -> object:
    return reactivate_supplier(store, args.supplier_id, actor=args.actor).to_dict()


def _supplier_quote(store: Store, args: argparse.Namespace) -> object:
    return record_quote(
        store,
        args.supplier_id,
        args.material,
        unit_cost_cents_per_kg=parse_cents(args.price, field="price"),
        actor=args.actor,
        min_quantity_mg=(
            parse_grams_to_mg(args.min_grams, field="min-grams") if args.min_grams else 0
        ),
        quoted_on=args.quoted_on,
        expires_on=args.expires_on,
        note=args.note,
    ).to_dict()


def _supplier_quotes(store: Store, args: argparse.Namespace) -> object:
    return [
        quote.to_dict()
        for quote in list_quotes(
            store,
            supplier_id=args.supplier,
            material_id=args.material,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _supplier_prices(store: Store, args: argparse.Namespace) -> object:
    return [
        point.to_dict() for point in price_history(store, args.material, supplier_id=args.supplier)
    ]
