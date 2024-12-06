"""Linking clay pieces to commissions.

A piece belongs to at most one active commission, must be owned by
the client, and cannot be terminal (sold/discarded/picked up).
Replacements for cracked pieces link with their own role; unlinking
keeps the history row.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.commissions import get_commission
from kilnkeeper.store import Store

ROLES = ("primary", "replacement", "extra")


@dataclass(frozen=True)
class CommissionPiece:
    id: int
    commission_id: int
    piece_id: int
    role: str
    linked_at: str
    unlinked_at: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "commission_id": self.commission_id,
            "piece_id": self.piece_id,
            "role": self.role,
            "linked_at": self.linked_at,
            "unlinked_at": self.unlinked_at,
        }


def _from_row(row: sqlite3.Row) -> CommissionPiece:
    return CommissionPiece(
        id=int(row["id"]),
        commission_id=int(row["commission_id"]),
        piece_id=int(row["piece_id"]),
        role=str(row["role"]),
        linked_at=str(row["linked_at"]),
        unlinked_at=row["unlinked_at"],
    )


def list_commission_pieces(
    store: Store, commission_id: int, *, active_only: bool = True
) -> list[CommissionPiece]:
    get_commission(store, commission_id)
    rows = store.all(
        "SELECT * FROM commission_pieces WHERE commission_id = ?"
        " AND (? = 0 OR unlinked_at IS NULL) ORDER BY id",
        (commission_id, int(active_only)),
    )
    return [_from_row(row) for row in rows]
