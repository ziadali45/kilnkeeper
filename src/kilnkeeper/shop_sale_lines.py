"""Shop sale line resolution and writing.

Split from :mod:`kilnkeeper.shop_sales` (the sale transaction);
``shop_sales`` imports these helpers.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.money import apply_percent
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.shop_listings import ShopListing, get_listing
from kilnkeeper.shop_products import ShopProduct, consume_stock, get_product
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant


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
