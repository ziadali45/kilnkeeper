"""Exhibition sales: an accepted entry sells off the wall.

The studio keeps its commission percent; the maker is owed the
rest. Paid-now sales settle at the desk, on-account sales raise a
sourced ``exhibition`` charge against the buyer member. The piece
moves to ``sold`` in the same transaction.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.billing import PAYMENT_METHODS, create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.exhibition_entries import get_entry
from kilnkeeper.exhibitions import get_exhibition
from kilnkeeper.members import get_member
from kilnkeeper.money import apply_percent
from kilnkeeper.pieces import transition_piece
from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class ExhibitionSale:
    id: int
    entry_id: int
    buyer_member_id: int | None
    price_cents: int
    commission_cents: int
    owed_cents: int
    payment_method: str
    charge_id: int | None
    payout_status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "entry_id": self.entry_id,
            "buyer_member_id": self.buyer_member_id,
            "price_cents": self.price_cents,
            "commission_cents": self.commission_cents,
            "owed_cents": self.owed_cents,
            "payment_method": self.payment_method,
            "charge_id": self.charge_id,
            "payout_status": self.payout_status,
        }


def _from_row(row: sqlite3.Row) -> ExhibitionSale:
    return ExhibitionSale(
        id=int(row["id"]),
        entry_id=int(row["entry_id"]),
        buyer_member_id=row["buyer_member_id"],
        price_cents=int(row["price_cents"]),
        commission_cents=int(row["commission_cents"]),
        owed_cents=int(row["owed_cents"]),
        payment_method=str(row["payment_method"]),
        charge_id=row["charge_id"],
        payout_status=str(row["payout_status"]),
    )


def get_sale(store: Store, sale_id: int) -> ExhibitionSale:
    return _from_row(get_or_404(store, "exhibition sale", sale_id))


def sell_entry(
    store: Store,
    entry_id: int,
    *,
    actor: str,
    payment_method: str = "cash",
    buyer_member_id: int | None = None,
    price_cents: int | None = None,
) -> ExhibitionSale:
    actor = require_actor(actor)
    if payment_method not in (*PAYMENT_METHODS, "on_account"):
        raise ValidationError(f"payment method must be one of {PAYMENT_METHODS} or on_account")
    if payment_method == "on_account" and buyer_member_id is None:
        raise ValidationError("an on-account exhibition sale needs a buyer member")
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "accepted":
            raise ConflictError(f"a {entry.status} entry cannot sell")
        show = get_exhibition(store, entry.exhibition_id)
        if show.status != "open":
            raise ConflictError(f"sales need an open exhibition, not {show.status}")
        price = entry.asking_price_cents if price_cents is None else price_cents
        if price <= 0:
            raise ValidationError("sale price must be positive")
        if buyer_member_id is not None:
            get_member(store, buyer_member_id)
        commission = apply_percent(price, show.commission_percent)
        owed = price - commission
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO exhibition_sales (entry_id, buyer_member_id, price_cents,"
            " commission_cents, owed_cents, payment_method, sold_by, sold_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (entry_id, buyer_member_id, price, commission, owed, payment_method, actor, stamp),
        )
        sale_id = int(cursor.lastrowid or 0)
        if payment_method == "on_account":
            assert buyer_member_id is not None
            charge = create_charge(
                store,
                member_id=buyer_member_id,
                kind="exhibition",
                amount_cents=price,
                description=f"Exhibition purchase from {show.name}",
                actor=actor,
                source_type="exhibition_sale",
                source_id=sale_id,
            )
            store.execute(
                "UPDATE exhibition_sales SET charge_id = ? WHERE id = ?", (charge.id, sale_id)
            )
        store.execute(
            "UPDATE exhibition_entries SET status = 'sold', updated_at = ? WHERE id = ?",
            (stamp, entry_id),
        )
        transition_piece(
            store, entry.piece_id, "sold", actor=actor, note=f"sold at {show.name}", via_shop=True
        )
        store.audit(
            actor=actor,
            action="exhibition_sale.completed",
            entity="exhibition_sale",
            entity_id=sale_id,
            detail={"entry_id": entry_id, "price_cents": price, "owed_cents": owed},
        )
        return get_sale(store, sale_id)


def list_sales(
    store: Store, *, payout_status: str | None = None, limit: int | None = None, offset: int = 0
) -> list[ExhibitionSale]:
    from kilnkeeper.query import ClauseBuilder, page_clause

    builder = ClauseBuilder().choice("payout_status", payout_status, ("owed", "paid"))
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM exhibition_sales{builder.where()} ORDER BY id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def pay_maker(
    store: Store, sale_id: int, *, actor: str, method: str = "cash", reference: str = ""
) -> ExhibitionSale:
    actor = require_actor(actor)
    if method not in PAYMENT_METHODS:
        raise ValidationError(f"payout method must be one of {PAYMENT_METHODS}")
    with store.transaction():
        sale = get_sale(store, sale_id)
        if sale.payout_status == "paid":
            raise ConflictError(f"exhibition sale {sale_id} maker already paid")
        store.execute(
            "UPDATE exhibition_sales SET payout_status = 'paid', paid_method = ?,"
            " paid_reference = ?, paid_at = ?, paid_by = ? WHERE id = ?",
            (method, reference.strip(), format_instant(now_utc()), actor, sale_id),
        )
        store.audit(
            actor=actor,
            action="exhibition_sale.maker_paid",
            entity="exhibition_sale",
            entity_id=sale_id,
            detail={"owed_cents": sale.owed_cents, "method": method},
        )
        return get_sale(store, sale_id)
