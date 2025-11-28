"""Maker payouts: owed at sale time, paid once.

Split from :mod:`kilnkeeper.shop_returns` (voids and returns);
``shop_returns`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import PAYMENT_METHODS
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.money import format_cents
from kilnkeeper.query import get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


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
