"""Consignment listings: a finished piece offered for sale.

Only a ``ready`` piece can be listed (a member may also sell a
picked-up piece by bringing it back to ``ready`` first — the desk
decides, the state machine stays honest). One active listing per
piece, enforced by a partial unique index and a friendly pre-check.
Price and commission are snapshotted at listing time.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.money import format_cents
from kilnkeeper.pieces import get_piece
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = ("listed", "sold", "withdrawn")


@dataclass(frozen=True)
class ShopListing:
    id: int
    piece_id: int
    piece_title: str
    member_id: int
    price_cents: int
    commission_percent: int
    status: str
    listed_at: str
    closed_at: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "piece_id": self.piece_id,
            "piece_title": self.piece_title,
            "member_id": self.member_id,
            "price_cents": self.price_cents,
            "price": format_cents(self.price_cents),
            "commission_percent": self.commission_percent,
            "status": self.status,
            "listed_at": self.listed_at,
            "closed_at": self.closed_at,
        }


_SELECT = (
    "SELECT l.*, p.title AS piece_title, p.member_id AS member_id"
    " FROM shop_listings l JOIN pieces p ON p.id = l.piece_id"
)


def _from_row(row: sqlite3.Row) -> ShopListing:
    return ShopListing(
        id=int(row["id"]),
        piece_id=int(row["piece_id"]),
        piece_title=str(row["piece_title"]),
        member_id=int(row["member_id"]),
        price_cents=int(row["price_cents"]),
        commission_percent=int(row["commission_percent"]),
        status=str(row["status"]),
        listed_at=str(row["listed_at"]),
        closed_at=row["closed_at"],
    )


def get_listing(store: Store, listing_id: int) -> ShopListing:
    get_or_404(store, "shop listing", listing_id)
    row = store.one(f"{_SELECT} WHERE l.id = ?", (listing_id,))
    assert row is not None
    return _from_row(row)


def active_listing_for_piece(store: Store, piece_id: int) -> ShopListing | None:
    row = store.one(f"{_SELECT} WHERE l.piece_id = ? AND l.status = 'listed'", (piece_id,))
    return None if row is None else _from_row(row)


def list_piece(
    store: Store,
    piece_id: int,
    *,
    price_cents: int,
    commission_percent: int = 0,
    actor: str,
) -> ShopListing:
    actor = require_actor(actor)
    if price_cents <= 0:
        raise ValidationError("listing price must be greater than zero")
    if not 0 <= commission_percent <= 100:
        raise ValidationError("commission percent must be between 0 and 100")
    with store.transaction():
        piece = get_piece(store, piece_id)
        if piece.state != "ready":
            raise ConflictError(
                f"piece {piece_id} is {piece.state}; only a ready piece can be listed",
                details={"piece_id": piece_id, "state": piece.state},
            )
        member = get_member(store, piece.member_id)
        if member.status == "left":
            raise ConflictError(
                "a member who has left cannot consign new pieces",
                details={"member_id": member.id},
            )
        live_entry = store.one(
            "SELECT id FROM exhibition_entries WHERE piece_id = ?"
            " AND status IN ('entered', 'accepted', 'waitlisted')",
            (piece_id,),
        )
        if live_entry is not None:
            raise ConflictError(
                f"piece {piece_id} has live exhibition entry {int(live_entry['id'])}",
                details={"piece_id": piece_id, "entry_id": int(live_entry["id"])},
            )
        existing = active_listing_for_piece(store, piece_id)
        if existing is not None:
            raise ConflictError(
                f"piece {piece_id} already has active listing {existing.id}",
                details={"listing_id": existing.id},
            )
        cursor = store.execute(
            "INSERT INTO shop_listings (piece_id, price_cents, commission_percent,"
            " status, listed_by, listed_at) VALUES (?, ?, ?, 'listed', ?, ?)",
            (
                piece_id,
                price_cents,
                commission_percent,
                actor,
                format_instant(now_utc()),
            ),
        )
        listing_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="shop.piece_listed",
            entity="shop_listing",
            entity_id=listing_id,
            detail={
                "piece_id": piece_id,
                "price_cents": price_cents,
                "commission_percent": commission_percent,
            },
        )
        return get_listing(store, listing_id)


def withdraw_listing(store: Store, listing_id: int, *, actor: str) -> ShopListing:
    actor = require_actor(actor)
    with store.transaction():
        listing = get_listing(store, listing_id)
        if listing.status != "listed":
            raise ConflictError(f"listing {listing_id} is {listing.status} and cannot be withdrawn")
        store.execute(
            "UPDATE shop_listings SET status = 'withdrawn', closed_at = ? WHERE id = ?",
            (format_instant(now_utc()), listing_id),
        )
        store.audit(
            actor=actor,
            action="shop.listing_withdrawn",
            entity="shop_listing",
            entity_id=listing_id,
            detail={"piece_id": listing.piece_id},
        )
        return get_listing(store, listing_id)


def list_listings(
    store: Store,
    *,
    status: str | None = None,
    member_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[ShopListing]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    if member_id is not None:
        builder.raw("p.member_id = ?", member_id)
    page, page_params = page_clause(limit, offset)
    sql = f"{_SELECT}{builder.where()} ORDER BY l.id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
