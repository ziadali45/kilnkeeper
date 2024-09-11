"""Clay pieces and their lifecycle state machine.

A piece moves thrown → drying → trimmed → bisque-queued → bisque-fired →
glazing → glaze-queued → glaze-fired → ready → picked up. The queued and
fired states are normally driven by kiln loads, but the transition table
lives here so every path — manual or load-driven — obeys the same rules.
Cracking can happen at any working stage; discarding is terminal. Every
transition appends a ``piece_events`` row, so "where is my mug and what
happened to it" always has an answer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.members import get_member
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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


def create_piece(
    store: Store,
    *,
    member_id: int,
    title: str,
    clay_body: str,
    weight_grams: int,
    actor: str,
    shelf_units: int = 1,
    shelf_resource_id: int | None = None,
    initial_state: str = "thrown",
    event_note: str = "",
    audit_detail: dict[str, object] | None = None,
) -> Piece:
    actor = require_actor(actor)
    cleaned_title = " ".join(title.split())
    cleaned_clay = " ".join(clay_body.split())
    if not cleaned_title:
        raise ValidationError("piece title must not be blank")
    if not cleaned_clay:
        raise ValidationError("clay body must not be blank")
    if weight_grams <= 0:
        raise ValidationError("weight_grams must be greater than zero")
    if shelf_units < 1:
        raise ValidationError("shelf_units must be at least 1")
    if initial_state not in STATES:
        raise ValidationError(f"state must be one of {STATES}, got {initial_state!r}")
    if initial_state == "sold":
        raise ValidationError("a piece becomes sold only through a shop sale")
    stamp = format_instant(now_utc())
    with store.transaction():
        get_member(store, member_id)
        if shelf_resource_id is not None:
            shelf = get_resource(store, shelf_resource_id)
            if shelf.kind != "shelf":
                raise ValidationError("a piece can only be shelved on a shelf resource")
        cursor = store.execute(
            "INSERT INTO pieces (member_id, title, clay_body, weight_grams, shelf_units,"
            " state, shelf_resource_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                cleaned_title,
                cleaned_clay,
                weight_grams,
                shelf_units,
                initial_state,
                shelf_resource_id,
                stamp,
                stamp,
            ),
        )
        piece_id = int(cursor.lastrowid or 0)
        # One honest event NULL -> initial state. An imported piece in a
        # later state does not claim firings this studio never witnessed.
        store.execute(
            "INSERT INTO piece_events (piece_id, from_state, to_state, actor, note, created_at)"
            " VALUES (?, NULL, ?, ?, ?, ?)",
            (piece_id, initial_state, actor, event_note.strip(), stamp),
        )
        store.audit(
            actor=actor,
            action="piece.created",
            entity="piece",
            entity_id=piece_id,
            detail={"member_id": member_id, "title": cleaned_title, **(audit_detail or {})},
        )
        return get_piece(store, piece_id)


def active_load_id(store: Store, piece_id: int) -> int | None:
    """The non-terminal kiln load holding this piece, if any."""
    row = store.one(
        "SELECT l.id AS load_id FROM kiln_load_items i"
        " JOIN kiln_loads l ON l.id = i.load_id"
        " WHERE i.piece_id = ? AND l.state IN ('planned', 'firing', 'cooling')"
        " ORDER BY l.id LIMIT 1",
        (piece_id,),
    )
    return None if row is None else int(row["load_id"])


def transition_piece(
    store: Store,
    piece_id: int,
    to_state: str,
    *,
    actor: str,
    note: str = "",
    via_load: bool = False,
    via_shop: bool = False,
) -> Piece:
    """Move a piece along its lifecycle.

    A piece inside a non-terminal kiln load is owned by that load: manual
    transitions are refused so a queued piece cannot be moved out from
    under the load (which would wedge the unload and could put the piece
    in two loads at once). Load operations pass ``via_load=True``.
    Likewise ``sold`` is reachable only through a shop sale and left
    only through a shop return/void: shop operations pass
    ``via_shop=True``, the desk cannot mark a piece sold by hand.
    """
    actor = require_actor(actor)
    if to_state not in STATES:
        raise ValidationError(f"state must be one of {STATES}, got {to_state!r}")
    with store.transaction():
        piece = get_piece(store, piece_id)
        if not via_shop and (to_state == "sold" or piece.state == "sold"):
            raise ConflictError(
                "sold pieces move only through the shop, not by hand",
                details={"piece_id": piece_id, "state": piece.state},
            )
        if not via_load:
            load_id = active_load_id(store, piece_id)
            if load_id is not None:
                raise ConflictError(
                    f"piece {piece_id} is in kiln load {load_id};"
                    " move it through the load, not by hand",
                    details={"piece_id": piece_id, "load_id": load_id},
                )
        if to_state not in TRANSITIONS[piece.state]:
            raise StateTransitionError(
                f"a piece in state {piece.state!r} cannot move to {to_state!r}",
                details={
                    "from": piece.state,
                    "to": to_state,
                    "allowed": list(piece.allowed_next()),
                },
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE pieces SET state = ?, updated_at = ? WHERE id = ?",
            (to_state, stamp, piece_id),
        )
        store.execute(
            "INSERT INTO piece_events (piece_id, from_state, to_state, actor, note, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (piece_id, piece.state, to_state, actor, note.strip(), stamp),
        )
        store.audit(
            actor=actor,
            action="piece.transitioned",
            entity="piece",
            entity_id=piece_id,
            detail={"from": piece.state, "to": to_state},
        )
        return get_piece(store, piece_id)


def piece_history(
    store: Store, piece_id: int, *, limit: int | None = None, offset: int = 0
) -> list[PieceEvent]:
    get_piece(store, piece_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM piece_events WHERE piece_id = ? ORDER BY id{page}",
        (piece_id, *page_params),
    )
    return [
        PieceEvent(
            id=int(row["id"]),
            piece_id=int(row["piece_id"]),
            from_state=row["from_state"],
            to_state=str(row["to_state"]),
            actor=str(row["actor"]),
            note=str(row["note"]),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]


def list_pieces(
    store: Store,
    *,
    member_id: int | None = None,
    state: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Piece]:
    builder = ClauseBuilder().eq("member_id", member_id).choice("state", state, STATES)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM pieces{builder.where()} ORDER BY updated_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]


def state_counts(store: Store) -> dict[str, int]:
    rows = store.all("SELECT state, COUNT(*) AS n FROM pieces GROUP BY state")
    counts = {state: 0 for state in STATES}
    for row in rows:
        counts[str(row["state"])] = int(row["n"])
    return counts
