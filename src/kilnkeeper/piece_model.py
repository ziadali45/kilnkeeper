"""Piece record, lifecycle states and transition table.

Split from :mod:`kilnkeeper.pieces` (creation and transitions);
``pieces`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

STATES = (
    "thrown",
    "drying",
    "trimmed",
    "bisque_queued",
    "bisque_fired",
    "glazing",
    "glaze_queued",
    "glaze_fired",
    "ready",
    "picked_up",
    "cracked",
    "discarded",
    "sold",
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "thrown": ("drying", "cracked", "discarded"),
    "drying": ("trimmed", "cracked", "discarded"),
    "trimmed": ("bisque_queued", "cracked", "discarded"),
    "bisque_queued": ("bisque_fired", "trimmed", "cracked"),
    "bisque_fired": ("glazing", "cracked", "discarded"),
    "glazing": ("glaze_queued", "bisque_fired", "cracked", "discarded"),
    "glaze_queued": ("glaze_fired", "glazing", "cracked"),
    "glaze_fired": ("ready", "glazing", "cracked"),
    "ready": ("picked_up", "cracked", "discarded", "sold"),
    "picked_up": ("sold",),
    "cracked": ("discarded",),
    "discarded": (),
    # Sold is terminal for ordinary purposes; only a shop return or
    # void moves a piece back to ready.
    "sold": ("ready",),
}

TERMINAL_STATES = ("picked_up", "discarded", "sold")


@dataclass(frozen=True)
class Piece:
    id: int
    member_id: int
    title: str
    clay_body: str
    weight_grams: int
    shelf_units: int
    state: str
    shelf_resource_id: int | None
    created_at: str
    updated_at: str

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    def allowed_next(self) -> tuple[str, ...]:
        return TRANSITIONS[self.state]

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "title": self.title,
            "clay_body": self.clay_body,
            "weight_grams": self.weight_grams,
            "shelf_units": self.shelf_units,
            "state": self.state,
            "shelf_resource_id": self.shelf_resource_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class PieceEvent:
    id: int
    piece_id: int
    from_state: str | None
    to_state: str
    actor: str
    note: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "piece_id": self.piece_id,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "actor": self.actor,
            "note": self.note,
            "created_at": self.created_at,
        }


def _from_row(row: sqlite3.Row) -> Piece:
    return Piece(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        title=str(row["title"]),
        clay_body=str(row["clay_body"]),
        weight_grams=int(row["weight_grams"]),
        shelf_units=int(row["shelf_units"]),
        state=str(row["state"]),
        shelf_resource_id=row["shelf_resource_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def get_piece(store: Store, piece_id: int) -> Piece:
    return _from_row(get_or_404(store, "piece", piece_id))
