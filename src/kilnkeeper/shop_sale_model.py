"""Shop sale records: sale and item shapes plus lookups.

Sale creation (the atomic transaction) lives in
:mod:`kilnkeeper.shop_sales`; voids and returns in
:mod:`kilnkeeper.shop_returns`. Both read through this record layer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ValidationError
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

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
