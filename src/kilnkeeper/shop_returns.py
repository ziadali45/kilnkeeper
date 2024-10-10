"""Sale voids, returns and maker payouts.

A void reverses a whole sale the same day it was made (after that,
returns are the honest path). Returns are per item and quantity,
with refund shares split cent-exact across the sale's lines so
returning everything refunds exactly the total. On-account refunds
land as negative adjustment charges sourced on the return row;
paid-now refunds record the method money went back by.

Maker payouts are owed at sale time and paid once. A void or return
reverses an unpaid payout and relists the piece. A payout already
paid stays paid, and the piece is *not* auto-relisted: reselling it
would owe the maker a second payout for one net sale. The listing is
withdrawn instead; relisting is a fresh, explicit decision after the
studio settles with the maker.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import PAYMENT_METHODS, create_charge, void_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.money import format_cents, split_cents
from kilnkeeper.pieces import transition_piece
from kilnkeeper.query import get_or_404, page_clause
from kilnkeeper.shop_listings import get_listing
from kilnkeeper.shop_products import get_product, restock
from kilnkeeper.shop_sales import Sale, SaleItem, get_sale
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant


def void_sale(
    store: Store,
    sale_id: int,
    *,
    actor: str,
    reason: str,
    now: datetime | None = None,
) -> Sale:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("voiding a sale needs a reason")
    moment = now or now_utc()
    with store.transaction():
        sale = get_sale(store, sale_id)
        if sale.status != "completed":
            raise ConflictError(f"sale {sale_id} is {sale.status} and cannot be voided")
        sold_at = parse_instant(sale.sold_at, field="sold_at")
        if sold_at.date() != moment.date():
            raise ConflictError(
                "only same-day sales can be voided; use returns after that",
                details={"sale_id": sale_id, "sold_at": sale.sold_at},
            )
        for item in sale.items:
            _reverse_item(
                store,
                item,
                item.quantity,
                actor,
                source_type="shop_void",
                source_id=item.id,
            )
        if sale.charge_id is not None:
            void_charge(store, sale.charge_id, actor=actor, reason=reason.strip())
        store.execute(
            "UPDATE shop_sales SET status = 'voided', voided_at = ?, voided_by = ?,"
            " void_reason = ? WHERE id = ?",
            (format_instant(moment), actor, reason.strip(), sale_id),
        )
        store.audit(
            actor=actor,
            action="shop.sale_voided",
            entity="shop_sale",
            entity_id=sale_id,
            detail={"receipt_number": sale.receipt_number, "reason": reason.strip()},
        )
        return get_sale(store, sale_id)


def _reverse_item(
    store: Store,
    item: SaleItem,
    quantity: int,
    actor: str,
    *,
    source_type: str,
    source_id: int,
) -> None:
    """Put stock/piece back and reverse an unpaid payout for a line.
    The stock movement sources on the void/return identity so partial
    returns of one line never collide."""
    if item.product_id is not None:
        product = get_product(store, item.product_id)
        restock(
            store,
            product,
            quantity,
            actor=actor,
            source_type=source_type,
            source_id=source_id,
        )
        return
    assert item.listing_id is not None
    listing = get_listing(store, item.listing_id)
    paid = store.one(
        "SELECT id FROM maker_payouts WHERE sale_item_id = ? AND status = 'paid'",
        (item.id,),
    )
    if paid is not None:
        # Maker already paid for this sale: never auto-relist, or a
        # resale would pay them twice. Withdraw; relist explicitly.
        store.execute(
            "UPDATE shop_listings SET status = 'withdrawn', closed_at = ? WHERE id = ?",
            (format_instant(now_utc()), listing.id),
        )
        store.audit(
            actor=actor,
            action="shop.listing_not_relisted",
            entity="shop_listing",
            entity_id=listing.id,
            detail={"payout_id": int(paid["id"]), "reason": "maker payout already paid"},
        )
    else:
        store.execute(
            "UPDATE shop_listings SET status = 'listed', closed_at = NULL WHERE id = ?",
            (listing.id,),
        )
        store.execute(
            "UPDATE maker_payouts SET status = 'reversed'"
            " WHERE sale_item_id = ? AND status = 'owed'",
            (item.id,),
        )
    transition_piece(
        store,
        listing.piece_id,
        "ready",
        actor=actor,
        note="shop reversal",
        via_shop=True,
    )


def return_item(
    store: Store,
    sale_id: int,
    item_id: int,
    quantity: int,
    *,
    actor: str,
    refund_method: str | None = None,
    reason: str = "",
    now: datetime | None = None,
) -> dict[str, object]:
    """Return some or all of one line. The refund share is the line's
    split of the sale total (discount and tax included), prorated by
    quantity with the final unit absorbing rounding, so returning
    every line refunds exactly what was paid."""
    actor = require_actor(actor)
    if quantity <= 0:
        raise ValidationError("return quantity must be greater than zero")
    if refund_method is not None and refund_method not in PAYMENT_METHODS:
        raise ValidationError(
            f"refund method must be one of {PAYMENT_METHODS}, got {refund_method!r}"
        )
    moment = now or now_utc()
    with store.transaction():
        sale = get_sale(store, sale_id)
        if sale.status in ("voided", "returned"):
            raise ConflictError(f"sale {sale_id} is {sale.status}; nothing to return")
        item = next((line for line in sale.items if line.id == item_id), None)
        if item is None:
            raise ValidationError(f"sale {sale_id} has no item {item_id}")
        remaining = item.quantity - item.returned_quantity
        if quantity > remaining:
            raise ConflictError(
                f"only {remaining} of item {item_id} left to return",
                details={"item_id": item_id, "remaining": remaining},
            )
        if sale.charge_id is None and sale.total_cents > 0 and refund_method is None:
            raise ValidationError("paid-now refunds need a refund method")
        refund = _refund_share(sale, item, quantity)
        cursor = store.execute(
            "INSERT INTO shop_returns (sale_id, sale_item_id, quantity, refund_cents,"
            " refund_method, reason, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sale_id,
                item_id,
                quantity,
                refund,
                refund_method,
                reason.strip(),
                actor,
                format_instant(moment),
            ),
        )
        return_id = int(cursor.lastrowid or 0)
        store.execute(
            "UPDATE shop_sale_items SET returned_quantity = returned_quantity + ? WHERE id = ?",
            (quantity, item_id),
        )
        _reverse_item(
            store,
            item,
            quantity,
            actor,
            source_type="shop_return",
            source_id=return_id,
        )
        if sale.charge_id is not None and refund > 0:
            assert sale.member_id is not None
            create_charge(
                store,
                member_id=sale.member_id,
                kind="adjustment",
                amount_cents=-refund,
                description=f"Shop return on receipt {sale.receipt_number}",
                actor=actor,
                source_type="shop_return",
                source_id=return_id,
            )
        updated = get_sale(store, sale_id)
        fully = all(line.returned_quantity == line.quantity for line in updated.items)
        store.execute(
            "UPDATE shop_sales SET status = ? WHERE id = ?",
            ("returned" if fully else "partially_returned", sale_id),
        )
        store.audit(
            actor=actor,
            action="shop.item_returned",
            entity="shop_sale",
            entity_id=sale_id,
            detail={"item_id": item_id, "quantity": quantity, "refund_cents": refund},
        )
        return {
            "return_id": return_id,
            "sale_id": sale_id,
            "item_id": item_id,
            "quantity": quantity,
            "refund_cents": refund,
            "refund": format_cents(refund),
            "sale_status": "returned" if fully else "partially_returned",
        }


def _refund_share(sale: Sale, item: SaleItem, quantity: int) -> int:
    if sale.gross_cents == 0:
        return 0
    shares = split_cents(sale.total_cents, [line.line_total_cents for line in sale.items])
    line_share = shares[[line.id for line in sale.items].index(item.id)]
    already = _prorated(line_share, item.returned_quantity, item.quantity)
    after = _prorated(line_share, item.returned_quantity + quantity, item.quantity)
    return after - already


def _prorated(total: int, part: int, whole: int) -> int:
    """Cumulative share for ``part`` of ``whole`` units; the last unit
    absorbs rounding so the full quantity returns ``total`` exactly."""
    if part >= whole:
        return total
    return split_cents(total, [part, whole - part])[0] if part else 0


@dataclass(frozen=True)
class MakerPayout:
    id: int
    member_id: int
    listing_id: int
    sale_item_id: int
    gross_cents: int
    commission_cents: int
    owed_cents: int
    status: str
    paid_at: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "listing_id": self.listing_id,
            "sale_item_id": self.sale_item_id,
            "gross_cents": self.gross_cents,
            "commission_cents": self.commission_cents,
            "owed_cents": self.owed_cents,
            "owed": format_cents(self.owed_cents),
            "status": self.status,
            "paid_at": self.paid_at,
        }


def _payout_from_row(row: sqlite3.Row) -> MakerPayout:
    return MakerPayout(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        listing_id=int(row["listing_id"]),
        sale_item_id=int(row["sale_item_id"]),
        gross_cents=int(row["gross_cents"]),
        commission_cents=int(row["commission_cents"]),
        owed_cents=int(row["owed_cents"]),
        status=str(row["status"]),
        paid_at=row["paid_at"],
    )


def list_payouts(
    store: Store,
    *,
    member_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[MakerPayout]:
    clauses: list[str] = []
    params: list[object] = []
    if member_id is not None:
        clauses.append("member_id = ?")
        params.append(member_id)
    if status is not None:
        if status not in ("owed", "paid", "reversed"):
            raise ValidationError(f"payout status must be owed/paid/reversed, got {status!r}")
        clauses.append("status = ?")
        params.append(status)
    page, page_params = page_clause(limit, offset)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(
        f"SELECT * FROM maker_payouts{where} ORDER BY id{page}",
        [*params, *page_params],
    )
    return [_payout_from_row(row) for row in rows]


def pay_payout(
    store: Store,
    payout_id: int,
    *,
    actor: str,
    method: str,
    reference: str = "",
    now: datetime | None = None,
) -> MakerPayout:
    """Pay a maker what they are owed, exactly once. A member who has
    left is still payable — the money is theirs."""
    actor = require_actor(actor)
    if method not in PAYMENT_METHODS:
        raise ValidationError(f"method must be one of {PAYMENT_METHODS}, got {method!r}")
    moment = now or now_utc()
    with store.transaction():
        row = get_or_404(store, "maker payout", payout_id)
        payout = _payout_from_row(row)
        if payout.status != "owed":
            raise ConflictError(f"payout {payout_id} is {payout.status}, not owed")
        store.execute(
            "UPDATE maker_payouts SET status = 'paid', paid_method = ?,"
            " paid_reference = ?, paid_at = ?, paid_by = ? WHERE id = ?",
            (method, reference.strip(), format_instant(moment), actor, payout_id),
        )
        store.audit(
            actor=actor,
            action="shop.payout_paid",
            entity="maker_payout",
            entity_id=payout_id,
            detail={"member_id": payout.member_id, "owed_cents": payout.owed_cents},
        )
        return _payout_from_row(get_or_404(store, "maker payout", payout_id))
