"""Exhibition sales: an accepted entry sells off the wall.

The studio keeps its commission percent; the maker is owed the
rest. Paid-now sales settle at the desk, on-account sales raise a
sourced ``exhibition`` charge against the buyer member. The piece
moves to ``sold`` in the same transaction.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store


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
