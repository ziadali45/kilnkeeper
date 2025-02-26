"""Shop commands: products, listings, sales, returns, payouts."""

from __future__ import annotations

import argparse

from kilnkeeper.billing import PAYMENT_METHODS
from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.errors import ValidationError
from kilnkeeper.money import parse_cents
from kilnkeeper.shop_listings import (
    STATUSES as LISTING_STATUSES,
)
from kilnkeeper.shop_listings import (
    get_listing,
    list_listings,
    list_piece,
    withdraw_listing,
)
from kilnkeeper.shop_products import (
    STATUSES as PRODUCT_STATUSES,
)
from kilnkeeper.shop_products import (
    adjust_stock,
    create_product,
    get_product,
    list_products,
    product_stock,
    receive_stock,
    retire_product,
)
from kilnkeeper.shop_returns import list_payouts, pay_payout, return_item, void_sale
from kilnkeeper.shop_sales import (
    STATUSES as SALE_STATUSES,
)
from kilnkeeper.shop_sales import (
    create_sale,
    get_sale,
    get_sale_by_receipt,
    list_sales,
)
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    handlers: HandlerMap = {}
    handlers.update(_register_products(sub))
    handlers.update(_register_listings(sub))
    handlers.update(_register_sales(sub))
    return handlers


def _register_products(sub: SubParsers) -> HandlerMap:
    product = sub.add_parser("product", help="shop products and stock")
    commands = product.add_subparsers(dest="product_command", required=True)

    add = commands.add_parser("add", help="create a product")
    add.add_argument("--sku", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--price", default="0")
    add.add_argument("--description", default="")
    add.add_argument("--material", type=int, help="link to a material")
    add.add_argument("--material-mg-per-unit", type=int)
    add_actor(add)

    listing = commands.add_parser("list", help="list products with stock")
    listing.add_argument("--status", choices=PRODUCT_STATUSES)
    add_page_args(listing)

    show = commands.add_parser("show", help="show one product with stock")
    show.add_argument("product_id", type=int)

    retire = commands.add_parser("retire", help="retire a product")
    retire.add_argument("product_id", type=int)
    add_actor(retire)

    receive = commands.add_parser("receive", help="receive countable stock")
    receive.add_argument("product_id", type=int)
    receive.add_argument("--quantity", type=int, required=True)
    add_actor(receive)

    adjust = commands.add_parser("adjust", help="signed stock correction")
    adjust.add_argument("product_id", type=int)
    adjust.add_argument("--quantity", type=int, required=True, help="signed delta")
    adjust.add_argument("--reason", required=True)
    adjust.add_argument("--waste", action="store_true")
    add_actor(adjust)

    return {
        ("product", "add"): _product_add,
        ("product", "list"): _product_list,
        ("product", "show"): _product_show,
        ("product", "retire"): _product_retire,
        ("product", "receive"): _product_receive,
        ("product", "adjust"): _product_adjust,
    }


def _with_stock(store: Store, product_id: int) -> dict[str, object]:
    product = get_product(store, product_id)
    payload = product.to_dict()
    payload["stock_units"] = product_stock(store, product)
    return payload


def _product_add(store: Store, args: argparse.Namespace) -> object:
    product = create_product(
        store,
        sku=args.sku,
        name=args.name,
        actor=args.actor,
        price_cents=parse_cents(args.price, field="price"),
        description=args.description,
        material_id=args.material,
        material_mg_per_unit=args.material_mg_per_unit,
    )
    return _with_stock(store, product.id)


def _product_list(store: Store, args: argparse.Namespace) -> object:
    return [
        _with_stock(store, product.id)
        for product in list_products(
            store, status=args.status, limit=args.limit, offset=args.offset
        )
    ]


def _product_show(store: Store, args: argparse.Namespace) -> object:
    return _with_stock(store, args.product_id)


def _product_retire(store: Store, args: argparse.Namespace) -> object:
    return retire_product(store, args.product_id, actor=args.actor).to_dict()


def _product_receive(store: Store, args: argparse.Namespace) -> object:
    stock = receive_stock(store, args.product_id, args.quantity, actor=args.actor)
    return {"product_id": args.product_id, "stock_units": stock}


def _product_adjust(store: Store, args: argparse.Namespace) -> object:
    stock = adjust_stock(
        store,
        args.product_id,
        args.quantity,
        actor=args.actor,
        reason=args.reason,
        waste=args.waste,
    )
    return {"product_id": args.product_id, "stock_units": stock}


def _register_listings(sub: SubParsers) -> HandlerMap:
    listing = sub.add_parser("listing", help="consigned pieces for sale")
    commands = listing.add_subparsers(dest="listing_command", required=True)

    add = commands.add_parser("add", help="list a ready piece")
    add.add_argument("--piece", type=int, required=True)
    add.add_argument("--price", required=True)
    add.add_argument("--commission-percent", type=int, default=0)
    add_actor(add)

    listing_cmd = commands.add_parser("list", help="list consignment listings")
    listing_cmd.add_argument("--status", choices=LISTING_STATUSES)
    listing_cmd.add_argument("--member", type=int)
    add_page_args(listing_cmd)

    show = commands.add_parser("show", help="show one listing")
    show.add_argument("listing_id", type=int)

    withdraw = commands.add_parser("withdraw", help="withdraw a listing")
    withdraw.add_argument("listing_id", type=int)
    add_actor(withdraw)

    return {
        ("listing", "add"): _listing_add,
        ("listing", "list"): _listing_list,
        ("listing", "show"): _listing_show,
        ("listing", "withdraw"): _listing_withdraw,
    }


def _listing_add(store: Store, args: argparse.Namespace) -> object:
    return list_piece(
        store,
        args.piece,
        price_cents=parse_cents(args.price, field="price"),
        commission_percent=args.commission_percent,
        actor=args.actor,
    ).to_dict()


def _listing_list(store: Store, args: argparse.Namespace) -> object:
    return [
        item.to_dict()
        for item in list_listings(
            store,
            status=args.status,
            member_id=args.member,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _listing_show(store: Store, args: argparse.Namespace) -> object:
    return get_listing(store, args.listing_id).to_dict()


def _listing_withdraw(store: Store, args: argparse.Namespace) -> object:
    return withdraw_listing(store, args.listing_id, actor=args.actor).to_dict()


def _register_sales(sub: SubParsers) -> HandlerMap:
    shop = sub.add_parser("shop", help="sales, returns and maker payouts")
    commands = shop.add_subparsers(dest="shop_command", required=True)

    sell = commands.add_parser("sell", help="complete a sale")
    sell.add_argument(
        "--product",
        action="append",
        default=[],
        metavar="ID:QTY",
        help="product line, repeatable",
    )
    sell.add_argument("--listing", type=int, action="append", default=[])
    sell.add_argument("--member", type=int)
    sell.add_argument("--pay", choices=PAYMENT_METHODS, help="paid-now method")
    sell.add_argument("--on-account", action="store_true")
    sell.add_argument("--discount-percent", type=int, default=0)
    sell.add_argument("--discount-reason", default="")
    sell.add_argument("--tax-percent", type=int, default=0)
    sell.add_argument("--promo", action="append", default=[], help="promo code, repeatable")
    sell.add_argument("--gift-card", action="append", default=[], metavar="CODE[:AMOUNT]")
    sell.add_argument("--request-id")
    add_actor(sell)

    listing = commands.add_parser("sales", help="list sales")
    listing.add_argument("--status", choices=SALE_STATUSES)
    listing.add_argument("--member", type=int)
    add_page_args(listing)

    show = commands.add_parser("sale", help="show one sale by id or receipt")
    show.add_argument("sale_id", type=int, nargs="?")
    show.add_argument("--receipt", type=int)

    void = commands.add_parser("void", help="void a same-day sale")
    void.add_argument("sale_id", type=int)
    void.add_argument("--reason", required=True)
    add_actor(void)

    ret = commands.add_parser("return", help="return part of a sale")
    ret.add_argument("sale_id", type=int)
    ret.add_argument("--item", type=int, required=True)
    ret.add_argument("--quantity", type=int, default=1)
    ret.add_argument("--refund-method", choices=PAYMENT_METHODS)
    ret.add_argument("--reason", default="")
    add_actor(ret)

    payouts = commands.add_parser("payouts", help="maker payouts owed/paid")
    payouts.add_argument("--member", type=int)
    payouts.add_argument("--status", choices=("owed", "paid", "reversed"))
    add_page_args(payouts)

    pay = commands.add_parser("payout-pay", help="pay a maker payout")
    pay.add_argument("payout_id", type=int)
    pay.add_argument("--method", required=True, choices=PAYMENT_METHODS)
    pay.add_argument("--reference", default="")
    add_actor(pay)

    return {
        ("shop", "sell"): _shop_sell,
        ("shop", "sales"): _shop_sales,
        ("shop", "sale"): _shop_sale,
        ("shop", "void"): _shop_void,
        ("shop", "return"): _shop_return,
        ("shop", "payouts"): _shop_payouts,
        ("shop", "payout-pay"): _shop_payout_pay,
    }


def _shop_sell(store: Store, args: argparse.Namespace) -> object:
    items: list[tuple[int, int]] = []
    for raw in args.product:
        product_id, separator, quantity = raw.partition(":")
        if not separator or not product_id.isdigit() or not quantity.isdigit():
            raise ValidationError(f"--product must be ID:QTY, got {raw!r}")
        items.append((int(product_id), int(quantity)))
    gift_cards: list[tuple[str, int | None]] = []
    for raw in args.gift_card:
        code, separator, amount = raw.rpartition(":")
        if separator and amount and all(char.isdigit() or char == "." for char in amount):
            gift_cards.append((code, parse_cents(amount)))
        else:
            gift_cards.append((raw, None))
    return create_sale(
        store,
        actor=args.actor,
        product_items=items,
        listing_ids=args.listing,
        member_id=args.member,
        payment_method=args.pay,
        on_account=args.on_account,
        discount_percent=args.discount_percent,
        discount_reason=args.discount_reason,
        tax_percent=args.tax_percent,
        promo_codes=args.promo,
        gift_cards=gift_cards,
        request_id=args.request_id,
    ).to_dict()


def _shop_sales(store: Store, args: argparse.Namespace) -> object:
    return [
        sale.to_dict()
        for sale in list_sales(
            store,
            status=args.status,
            member_id=args.member,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _shop_sale(store: Store, args: argparse.Namespace) -> object:
    if args.receipt is not None:
        return get_sale_by_receipt(store, args.receipt).to_dict()
    if args.sale_id is None:
        raise ValidationError("pass a sale id or --receipt NUMBER")
    return get_sale(store, args.sale_id).to_dict()


def _shop_void(store: Store, args: argparse.Namespace) -> object:
    return void_sale(store, args.sale_id, actor=args.actor, reason=args.reason).to_dict()


def _shop_return(store: Store, args: argparse.Namespace) -> object:
    return return_item(
        store,
        args.sale_id,
        args.item,
        args.quantity,
        actor=args.actor,
        refund_method=args.refund_method,
        reason=args.reason,
    )


def _shop_payouts(store: Store, args: argparse.Namespace) -> object:
    return [
        payout.to_dict()
        for payout in list_payouts(
            store,
            member_id=args.member,
            status=args.status,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _shop_payout_pay(store: Store, args: argparse.Namespace) -> object:
    return pay_payout(
        store,
        args.payout_id,
        actor=args.actor,
        method=args.method,
        reference=args.reference,
    ).to_dict()
