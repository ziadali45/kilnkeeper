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
from kilnkeeper.errors import ValidationError
from kilnkeeper.money import parse_cents
from kilnkeeper.purchase_orders import (
    STATUSES as PO_STATUSES,
)
from kilnkeeper.purchase_orders import (
    add_line,
    cancel_line,
    cancel_order,
    close_short,
    create_purchase_order,
    get_purchase_order,
    list_lines,
    list_purchase_orders,
    order_totals,
    place_order,
    remove_line,
    update_draft_order,
)
from kilnkeeper.receiving import list_receipts, receive_goods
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
    handlers.update(_register_orders(sub))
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


def _register_orders(sub: SubParsers) -> HandlerMap:
    po = sub.add_parser("po", help="purchase orders and goods receiving")
    commands = po.add_subparsers(dest="po_command", required=True)

    create = commands.add_parser("create", help="create a draft purchase order")
    create.add_argument("--supplier", type=int, required=True)
    create.add_argument("--expected-on")
    create.add_argument("--notes", default="")
    add_actor(create)

    listing = commands.add_parser("list", help="list purchase orders")
    listing.add_argument("--status", choices=PO_STATUSES)
    listing.add_argument("--supplier", type=int)
    add_page_args(listing)

    show = commands.add_parser("show", help="show an order with lines and totals")
    show.add_argument("order_id", type=int)

    update = commands.add_parser("update", help="edit a draft order header")
    update.add_argument("order_id", type=int)
    update.add_argument("--expected-on")
    update.add_argument("--clear-expected-on", action="store_true")
    update.add_argument("--notes")
    add_actor(update)

    add = commands.add_parser("add-line", help="add a line to a draft order")
    add.add_argument("order_id", type=int)
    add.add_argument("--material", type=int, required=True)
    add.add_argument("--grams", required=True)
    add.add_argument("--price", help="expected price per kilogram")
    add.add_argument("--note", default="")
    add_actor(add)

    remove = commands.add_parser("remove-line", help="remove a draft line")
    remove.add_argument("order_id", type=int)
    remove.add_argument("line_id", type=int)
    add_actor(remove)

    place = commands.add_parser("place", help="place a draft order")
    place.add_argument("order_id", type=int)
    add_actor(place)

    cancel = commands.add_parser("cancel", help="cancel an order's remainder")
    cancel.add_argument("order_id", type=int)
    cancel.add_argument("--reason", required=True)
    add_actor(cancel)

    cancel_one = commands.add_parser("cancel-line", help="cancel one line's remainder")
    cancel_one.add_argument("order_id", type=int)
    cancel_one.add_argument("line_id", type=int)
    cancel_one.add_argument("--reason", required=True)
    add_actor(cancel_one)

    receive = commands.add_parser(
        "receive", help="receive goods: --line ID:GRAMS:COST (repeatable)"
    )
    receive.add_argument("order_id", type=int)
    receive.add_argument("--line", action="append", required=True, dest="lines")
    receive.add_argument("--request-id")
    receive.add_argument("--allow-over-receipt", action="store_true")
    receive.add_argument("--note", default="")
    add_actor(receive)

    close = commands.add_parser("close-short", help="accept a short delivery as final")
    close.add_argument("order_id", type=int)
    close.add_argument("--reason", required=True)
    add_actor(close)

    receipts = commands.add_parser("receipts", help="list goods receipts for an order")
    receipts.add_argument("order_id", type=int)

    return {
        ("po", "create"): _po_create,
        ("po", "list"): _po_list,
        ("po", "show"): _po_show,
        ("po", "update"): _po_update,
        ("po", "add-line"): _po_add_line,
        ("po", "remove-line"): _po_remove_line,
        ("po", "place"): _po_place,
        ("po", "cancel"): _po_cancel,
        ("po", "cancel-line"): _po_cancel_line,
        ("po", "receive"): _po_receive,
        ("po", "close-short"): _po_close_short,
        ("po", "receipts"): _po_receipts,
    }


def _po_payload(store: Store, order_id: int) -> dict[str, object]:
    payload = get_purchase_order(store, order_id).to_dict()
    payload["lines"] = [line.to_dict() for line in list_lines(store, order_id)]
    payload["totals"] = order_totals(store, order_id).to_dict()
    return payload


def _po_create(store: Store, args: argparse.Namespace) -> object:
    order = create_purchase_order(
        store,
        args.supplier,
        actor=args.actor,
        expected_on=args.expected_on,
        notes=args.notes,
    )
    return _po_payload(store, order.id)


def _po_list(store: Store, args: argparse.Namespace) -> object:
    return [
        order.to_dict()
        for order in list_purchase_orders(
            store,
            status=args.status,
            supplier_id=args.supplier,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _po_show(store: Store, args: argparse.Namespace) -> object:
    return _po_payload(store, args.order_id)


def _po_update(store: Store, args: argparse.Namespace) -> object:
    update_draft_order(
        store,
        args.order_id,
        actor=args.actor,
        expected_on=args.expected_on,
        clear_expected_on=args.clear_expected_on,
        notes=args.notes,
    )
    return _po_payload(store, args.order_id)


def _po_add_line(store: Store, args: argparse.Namespace) -> object:
    return add_line(
        store,
        args.order_id,
        args.material,
        ordered_mg=parse_grams_to_mg(args.grams),
        actor=args.actor,
        expected_unit_cost_cents_per_kg=(
            parse_cents(args.price, field="price") if args.price else None
        ),
        note=args.note,
    ).to_dict()


def _po_remove_line(store: Store, args: argparse.Namespace) -> object:
    remove_line(store, args.order_id, args.line_id, actor=args.actor)
    return {"order_id": args.order_id, "removed_line_id": args.line_id}


def _po_place(store: Store, args: argparse.Namespace) -> object:
    place_order(store, args.order_id, actor=args.actor)
    return _po_payload(store, args.order_id)


def _po_cancel(store: Store, args: argparse.Namespace) -> object:
    cancel_order(store, args.order_id, actor=args.actor, reason=args.reason)
    return _po_payload(store, args.order_id)


def _po_cancel_line(store: Store, args: argparse.Namespace) -> object:
    return cancel_line(
        store, args.order_id, args.line_id, actor=args.actor, reason=args.reason
    ).to_dict()


def _parse_receipt_line(raw: str) -> tuple[int, int, int]:
    parts = raw.split(":")
    if len(parts) != 3:
        raise ValidationError(f"--line must be ID:GRAMS:COST, got {raw!r}")
    try:
        line_id = int(parts[0])
    except ValueError as exc:
        raise ValidationError(f"--line id must be an integer, got {raw!r}") from exc
    return (
        line_id,
        parse_grams_to_mg(parts[1]),
        parse_cents(parts[2], field="line cost"),
    )


def _po_receive(store: Store, args: argparse.Namespace) -> object:
    receipt = receive_goods(
        store,
        args.order_id,
        [_parse_receipt_line(raw) for raw in args.lines],
        actor=args.actor,
        request_id=args.request_id,
        allow_over_receipt=args.allow_over_receipt,
        note=args.note,
    )
    payload = receipt.to_dict()
    payload["order_status"] = get_purchase_order(store, args.order_id).status
    return payload


def _po_close_short(store: Store, args: argparse.Namespace) -> object:
    close_short(store, args.order_id, actor=args.actor, reason=args.reason)
    return _po_payload(store, args.order_id)


def _po_receipts(store: Store, args: argparse.Namespace) -> object:
    return [receipt.to_dict() for receipt in list_receipts(store, args.order_id)]
