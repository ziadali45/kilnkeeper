"""Shop sales: one atomic transaction per sale.

Either the whole sale lands — stock drawn, listings closed, pieces
sold, maker payouts owed, receipt number issued, money settled — or
nothing does. Receipt numbers are sequential under the write lock
(MAX+1 inside BEGIN IMMEDIATE), never reused after a void.

Settlement is exactly one of: paid now (a payment method, no billing
rows) or on account (a sourced ``shop`` charge; members only). A
zero-total sale (100% discount) needs neither. Discount applies
before tax; both are integer percents rounded half-up and
snapshotted. A consignment discount is shared with the maker before
the commission split, so the payout is computed on the discounted
line share.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import PAYMENT_METHODS, create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.gift_cards import get_card_by_code, record_gift_event
from kilnkeeper.gift_redemption import check_redeemable
from kilnkeeper.members import get_member
from kilnkeeper.money import apply_percent, format_cents, split_cents
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.pricing import BasketLine, evaluate_promos
from kilnkeeper.promo_applications import record_applications
from kilnkeeper.promos import find_rule_by_code, list_rules
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.shop_listings import ShopListing, get_listing
from kilnkeeper.shop_products import ShopProduct, consume_stock, get_product
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = ("completed", "voided", "partially_returned", "returned")


@dataclass(frozen=True)
class SaleItem:
    id: int
    sale_id: int
    product_id: int | None
    listing_id: int | None
    description: str
    quantity: int
    unit_price_cents: int
    line_total_cents: int
    returned_quantity: int

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "product_id": self.product_id,
            "listing_id": self.listing_id,
            "description": self.description,
            "quantity": self.quantity,
            "unit_price_cents": self.unit_price_cents,
            "line_total_cents": self.line_total_cents,
            "returned_quantity": self.returned_quantity,
        }


@dataclass(frozen=True)
class Sale:
    id: int
    receipt_number: int
    member_id: int | None
    status: str
    gross_cents: int
    discount_percent: int
    discount_cents: int
    tax_percent: int
    tax_cents: int
    total_cents: int
    payment_method: str | None
    charge_id: int | None
    promo_discount_cents: int = 0
    gift_tender_cents: int = 0
    sold_at: str = ""
    items: tuple[SaleItem, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "receipt_number": self.receipt_number,
            "member_id": self.member_id,
            "status": self.status,
            "gross_cents": self.gross_cents,
            "discount_percent": self.discount_percent,
            "discount_cents": self.discount_cents,
            "tax_percent": self.tax_percent,
            "tax_cents": self.tax_cents,
            "total_cents": self.total_cents,
            "total": format_cents(self.total_cents),
            "payment_method": self.payment_method,
            "charge_id": self.charge_id,
            "promo_discount_cents": self.promo_discount_cents,
            "gift_tender_cents": self.gift_tender_cents,
            "sold_at": self.sold_at,
            "items": [item.to_dict() for item in self.items],
        }


def _item_from_row(row: sqlite3.Row) -> SaleItem:
    return SaleItem(
        id=int(row["id"]),
        sale_id=int(row["sale_id"]),
        product_id=row["product_id"],
        listing_id=row["listing_id"],
        description=str(row["description"]),
        quantity=int(row["quantity"]),
        unit_price_cents=int(row["unit_price_cents"]),
        line_total_cents=int(row["line_total_cents"]),
        returned_quantity=int(row["returned_quantity"]),
    )


def _sale_from_row(store: Store, row: sqlite3.Row, *, with_items: bool) -> Sale:
    items: tuple[SaleItem, ...] = ()
    if with_items:
        items = tuple(
            _item_from_row(item)
            for item in store.all(
                "SELECT * FROM shop_sale_items WHERE sale_id = ? ORDER BY id",
                (int(row["id"]),),
            )
        )
    return Sale(
        id=int(row["id"]),
        receipt_number=int(row["receipt_number"]),
        member_id=row["member_id"],
        status=str(row["status"]),
        gross_cents=int(row["gross_cents"]),
        discount_percent=int(row["discount_percent"]),
        discount_cents=int(row["discount_cents"]),
        tax_percent=int(row["tax_percent"]),
        tax_cents=int(row["tax_cents"]),
        total_cents=int(row["total_cents"]),
        payment_method=row["payment_method"],
        charge_id=row["charge_id"],
        promo_discount_cents=int(row["promo_discount_cents"]),
        gift_tender_cents=int(row["gift_tender_cents"]),
        sold_at=str(row["sold_at"]),
        items=items,
    )


def get_sale(store: Store, sale_id: int) -> Sale:
    return _sale_from_row(store, get_or_404(store, "shop sale", sale_id), with_items=True)


def get_sale_by_receipt(store: Store, receipt_number: int) -> Sale:
    row = store.one("SELECT * FROM shop_sales WHERE receipt_number = ?", (receipt_number,))
    if row is None:
        raise ValidationError(f"no sale with receipt number {receipt_number}")
    return _sale_from_row(store, row, with_items=True)


def list_sales(
    store: Store,
    *,
    status: str | None = None,
    member_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Sale]:
    builder = ClauseBuilder().choice("status", status, STATUSES).eq("member_id", member_id)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM shop_sales{builder.where()} ORDER BY receipt_number DESC{page}"
    return [
        _sale_from_row(store, row, with_items=False)
        for row in store.all(sql, [*builder.params, *page_params])
    ]


def create_sale(
    store: Store,
    *,
    actor: str,
    product_items: list[tuple[int, int]] | None = None,
    listing_ids: list[int] | None = None,
    member_id: int | None = None,
    payment_method: str | None = None,
    on_account: bool = False,
    discount_percent: int = 0,
    discount_reason: str = "",
    tax_percent: int = 0,
    promo_codes: list[str] | None = None,
    gift_cards: list[tuple[str, int | None]] | None = None,
    request_id: str | None = None,
    now: datetime | None = None,
) -> Sale:
    """Sell products and/or consigned pieces in one transaction.

    ``product_items`` is (product_id, quantity) pairs; duplicates are
    merged. Every line is validated before any row is written, and
    the whole sale shares one transaction, so a failure anywhere
    leaves no sale, no stock movement and no charge.
    """
    actor = require_actor(actor)
    products = _merge_product_items(product_items or [])
    listings = list(dict.fromkeys(listing_ids or []))
    if not products and not listings:
        raise ValidationError("a sale needs at least one product or listing")
    if len(listings) != len(listing_ids or []):
        raise ValidationError("the same listing cannot be sold twice in one sale")
    for label, percent in (("discount", discount_percent), ("tax", tax_percent)):
        if not 0 <= percent <= 100:
            raise ValidationError(f"{label} percent must be between 0 and 100")
    if discount_percent and not discount_reason.strip():
        raise ValidationError("a discounted sale needs a discount reason")
    if payment_method is not None and payment_method not in PAYMENT_METHODS:
        raise ValidationError(
            f"payment method must be one of {PAYMENT_METHODS}, got {payment_method!r}"
        )
    if payment_method is not None and on_account:
        raise ValidationError("a sale is paid now or on account, not both")
    request = request_id.strip() if request_id is not None else None
    if request_id is not None and not request:
        raise ValidationError("request_id must not be blank")
    moment = now or now_utc()
    with store.transaction():
        if request is not None:
            prior = store.one("SELECT id FROM shop_sales WHERE request_id = ?", (request,))
            if prior is not None:
                sale = get_sale(store, int(prior["id"]))
                recorded_products = sorted(
                    (int(item.product_id), item.quantity)
                    for item in sale.items
                    if item.product_id is not None
                )
                recorded_listings = sorted(
                    int(item.listing_id) for item in sale.items if item.listing_id is not None
                )
                if (
                    sale.member_id != member_id
                    or sale.discount_percent != discount_percent
                    or sale.tax_percent != tax_percent
                    or sale.payment_method != payment_method
                    or (sale.charge_id is not None) != on_account
                    or recorded_products != products
                    or recorded_listings != sorted(listings)
                ):
                    raise ConflictError(
                        "request_id was already used for a different sale",
                        details={"request_id": request, "sale_id": sale.id},
                    )
                return sale
        if member_id is not None:
            member = get_member(store, member_id)
            if on_account and member.status == "left":
                raise ConflictError("a member who has left cannot buy on account")
        if on_account and member_id is None:
            raise ValidationError("on-account sales need a member; walk-ins pay now")
        lines = _resolve_lines(store, products, listings)
        gross = sum(line[4] for line in lines)
        basket = [
            BasketLine(
                key=str(index),
                scope="shop",
                amount_cents=line[4],
                product_id=line[1],
                consignment=line[0] == "listing",
            )
            for index, line in enumerate(lines)
        ]
        rules = []
        for code in promo_codes or []:
            rule = find_rule_by_code(store, code)
            if rule is None:
                raise ValidationError(f"no promo rule with code {code!r}")
            rules.append(rule)
        rules += [
            rule
            for rule in list_rules(store, status="active", limit=1000)
            if not rule.code and rule.scope in ("shop", "any")
        ]
        manual_estimate = apply_percent(gross, discount_percent)
        priced = evaluate_promos(rules, basket, now=moment, manual_discount_cents=manual_estimate)
        promo_discount = sum(item.discount_cents for item in priced)
        discount = apply_percent(gross - promo_discount, discount_percent)
        tax = apply_percent(gross - promo_discount - discount, tax_percent)
        total = gross - promo_discount - discount + tax
        gift_allocations: list[tuple[int, int]] = []
        seen_cards: set[int] = set()
        remaining_due = total
        for code, requested in gift_cards or []:
            card = get_card_by_code(store, code)
            if card.id in seen_cards:
                raise ValidationError("the same gift card cannot tender twice in one sale")
            seen_cards.add(card.id)
            balance = check_redeemable(store, card, now=moment)
            amount = min(balance, remaining_due) if requested is None else requested
            if amount <= 0 or amount > balance or amount > remaining_due:
                raise ConflictError(
                    "gift card tender exceeds balance or amount due",
                    details={"balance_cents": balance, "remaining_due_cents": remaining_due},
                )
            gift_allocations.append((card.id, amount))
            remaining_due -= amount
        gift_tender = total - remaining_due
        if remaining_due > 0 and payment_method is None and not on_account:
            raise ValidationError("pass a payment method or put the sale on account")
        if remaining_due == 0 and (payment_method is not None or on_account):
            raise ValidationError("gift cards cover the total; no other tender is needed")
        next_receipt = store.scalar("SELECT COALESCE(MAX(receipt_number), 0) + 1 FROM shop_sales")
        receipt = next_receipt if isinstance(next_receipt, int) else 1
        cursor = store.execute(
            "INSERT INTO shop_sales (receipt_number, member_id, status, gross_cents,"
            " discount_percent, discount_cents, discount_reason, tax_percent,"
            " tax_cents, total_cents, payment_method, charge_id, sold_by, sold_at,"
            " request_id, promo_discount_cents, gift_tender_cents)"
            " VALUES (?, ?, 'completed', ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
            (
                receipt,
                member_id,
                gross,
                discount_percent,
                discount,
                discount_reason.strip(),
                tax_percent,
                tax,
                total,
                payment_method,
                actor,
                format_instant(moment),
                request,
                promo_discount,
                gift_tender,
            ),
        )
        sale_id = int(cursor.lastrowid or 0)
        if priced:
            record_applications(
                store,
                priced,
                source_type="shop_sale",
                source_id=sale_id,
                member_id=member_id,
                actor=actor,
                now=moment,
            )
        promo_shares = [0] * len(lines)
        maker_promo_shares = [0] * len(lines)
        for item in priced:
            for key, share in item.line_shares:
                promo_shares[int(key)] += share
                if item.rule.discount_bearer == "maker":
                    maker_promo_shares[int(key)] += share
        remaining = [line[4] - promo_shares[index] for index, line in enumerate(lines)]
        manual_shares = split_cents(discount, remaining) if gross > 0 else [0] * len(lines)
        discounted_shares = [
            line[4] - manual_shares[index] - maker_promo_shares[index]
            for index, line in enumerate(lines)
        ]
        for line, share in zip(lines, discounted_shares, strict=True):
            _write_line(store, sale_id, line, share, actor, moment)
        for card_id, amount in gift_allocations:
            record_gift_event(
                store,
                card_id,
                kind="redeem",
                amount_cents=-amount,
                actor=actor,
                source_type="shop_sale",
                source_id=sale_id,
                now=moment,
            )
            store.execute(
                "INSERT INTO shop_sale_tenders (sale_id, kind, gift_card_id,"
                " amount_cents) VALUES (?, 'gift_card', ?, ?)",
                (sale_id, card_id, amount),
            )
        if on_account and remaining_due > 0:
            assert member_id is not None
            charge = create_charge(
                store,
                member_id=member_id,
                kind="shop",
                amount_cents=remaining_due,
                description=f"Shop sale receipt {receipt}",
                actor=actor,
                source_type="shop_sale",
                source_id=sale_id,
            )
            store.execute(
                "UPDATE shop_sales SET charge_id = ? WHERE id = ?",
                (charge.id, sale_id),
            )
            store.execute(
                "INSERT INTO shop_sale_tenders (sale_id, kind, amount_cents, charge_id)"
                " VALUES (?, 'on_account', ?, ?)",
                (sale_id, remaining_due, charge.id),
            )
        elif payment_method is not None and remaining_due > 0:
            store.execute(
                "INSERT INTO shop_sale_tenders (sale_id, kind, method, amount_cents)"
                " VALUES (?, 'paid_now', ?, ?)",
                (sale_id, payment_method, remaining_due),
            )
        store.audit(
            actor=actor,
            action="shop.sale_completed",
            entity="shop_sale",
            entity_id=sale_id,
            detail={"receipt_number": receipt, "total_cents": total},
        )
        return get_sale(store, sale_id)


def _merge_product_items(items: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: dict[int, int] = {}
    for product_id, quantity in items:
        if quantity <= 0:
            raise ValidationError("sale quantity must be greater than zero")
        merged[product_id] = merged.get(product_id, 0) + quantity
    return sorted(merged.items())


# A resolved line: (kind, product_id, listing_id, description,
# line_total_cents, quantity, unit_price_cents, extra) where extra is
# the listing for consignment lines.
_Line = tuple[str, int | None, int | None, str, int, int, int, object]


def _resolve_lines(
    store: Store,
    products: list[tuple[int, int]],
    listing_ids: list[int],
) -> list[_Line]:
    lines: list[_Line] = []
    for product_id, quantity in products:
        product = get_product(store, product_id)
        if product.status != "active":
            raise ConflictError(f"product {product.sku} is retired and cannot be sold")
        lines.append(
            (
                "product",
                product.id,
                None,
                f"{product.name} ({product.sku})",
                product.price_cents * quantity,
                quantity,
                product.price_cents,
                product,
            )
        )
    for listing_id in listing_ids:
        listing = get_listing(store, listing_id)
        if listing.status != "listed":
            raise ConflictError(f"listing {listing_id} is {listing.status} and cannot be sold")
        piece = get_piece(store, listing.piece_id)
        if piece.state != "ready":
            raise ConflictError(f"listed piece {piece.id} is {piece.state}, not ready to sell")
        lines.append(
            (
                "listing",
                None,
                listing.id,
                f"{listing.piece_title} (consigned piece {listing.piece_id})",
                listing.price_cents,
                1,
                listing.price_cents,
                listing,
            )
        )
    return lines


def _write_line(
    store: Store,
    sale_id: int,
    line: _Line,
    discounted_share: int,
    actor: str,
    moment: datetime,
) -> None:
    kind, product_id, listing_id, description, line_total, quantity, unit, extra = line
    cursor = store.execute(
        "INSERT INTO shop_sale_items (sale_id, product_id, listing_id, description,"
        " quantity, unit_price_cents, line_total_cents)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sale_id, product_id, listing_id, description, quantity, unit, line_total),
    )
    item_id = int(cursor.lastrowid or 0)
    if kind == "product":
        assert isinstance(extra, ShopProduct)
        consume_stock(
            store,
            extra,
            quantity,
            actor=actor,
            source_type="shop_sale_item",
            source_id=item_id,
        )
        return

    assert isinstance(extra, ShopListing)
    store.execute(
        "UPDATE shop_listings SET status = 'sold', closed_at = ? WHERE id = ?",
        (format_instant(moment), extra.id),
    )
    transition_piece(store, extra.piece_id, "sold", actor=actor, note="shop sale", via_shop=True)
    commission = apply_percent(discounted_share, extra.commission_percent)
    store.execute(
        "INSERT INTO maker_payouts (member_id, listing_id, sale_item_id, gross_cents,"
        " commission_cents, owed_cents, status, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 'owed', ?)",
        (
            extra.member_id,
            extra.id,
            item_id,
            discounted_share,
            commission,
            discounted_share - commission,
            format_instant(moment),
        ),
    )
