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
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.pieces import get_piece
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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


def link_piece(
    store: Store,
    commission_id: int,
    piece_id: int,
    *,
    actor: str,
    role: str = "primary",
) -> CommissionPiece:
    actor = require_actor(actor)
    if role not in ROLES:
        raise ValidationError(f"role must be one of {ROLES}, got {role!r}")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status in ("delivered", "cancelled"):
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " pieces can no longer be linked",
                details={"commission_id": commission_id, "status": commission.status},
            )
        piece = get_piece(store, piece_id)
        if piece.member_id != commission.client_member_id:
            raise ConflictError(
                f"piece {piece_id} belongs to member {piece.member_id}, not the commission client",
                details={"piece_id": piece_id, "member_id": piece.member_id},
            )
        if piece.state in ("sold", "discarded", "picked_up"):
            raise ConflictError(
                f"piece {piece_id} is {piece.state} and cannot be commissioned",
                details={"piece_id": piece_id, "state": piece.state},
            )
        existing = store.one(
            "SELECT commission_id FROM commission_pieces"
            " WHERE piece_id = ? AND unlinked_at IS NULL",
            (piece_id,),
        )
        if existing is not None:
            raise ConflictError(
                f"piece {piece_id} is already linked to commission"
                f" {int(existing['commission_id'])}",
                details={
                    "piece_id": piece_id,
                    "commission_id": int(existing["commission_id"]),
                },
            )
        cursor = store.execute(
            "INSERT INTO commission_pieces (commission_id, piece_id, role,"
            " linked_by, linked_at) VALUES (?, ?, ?, ?, ?)",
            (commission_id, piece_id, role, actor, format_instant(now_utc())),
        )
        link_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="commission.piece_linked",
            entity="commission",
            entity_id=commission_id,
            detail={"piece_id": piece_id, "role": role},
        )
        row = store.one("SELECT * FROM commission_pieces WHERE id = ?", (link_id,))
        assert row is not None
        return _from_row(row)


def unlink_piece(
    store: Store, commission_id: int, piece_id: int, *, actor: str, reason: str
) -> None:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("unlinking a piece requires a reason")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status in ("delivered", "cancelled"):
            raise ConflictError(
                f"commission {commission_id} is {commission.status}; its piece history is final",
                details={"commission_id": commission_id, "status": commission.status},
            )
        row = store.one(
            "SELECT id FROM commission_pieces WHERE commission_id = ?"
            " AND piece_id = ? AND unlinked_at IS NULL",
            (commission_id, piece_id),
        )
        if row is None:
            raise ConflictError(
                f"piece {piece_id} is not linked to commission {commission_id}",
                details={"piece_id": piece_id, "commission_id": commission_id},
            )
        store.execute(
            "UPDATE commission_pieces SET unlinked_at = ?, unlink_reason = ? WHERE id = ?",
            (format_instant(now_utc()), reason.strip(), int(row["id"])),
        )
        store.audit(
            actor=actor,
            action="commission.piece_unlinked",
            entity="commission",
            entity_id=commission_id,
            detail={"piece_id": piece_id, "reason": reason.strip()},
        )
