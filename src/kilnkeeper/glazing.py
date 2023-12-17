"""Applying glaze to pieces, and undoing a mis-recorded application.

Only bisque-fired ware takes glaze: the first application moves the
piece to ``glazing`` in the same transaction, later applications layer
on top. Cost per millilitre is fixed at mix time (batch cost over
initial volume), so water top-ups never rewrite the cost of glaze
already on a piece. Charging the member is opt-in per recipe via its
markup percent; the default is cost tracking only. Voiding an
application voids its charge but never returns volume to the bucket —
dipped glaze is not recoverable.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from kilnkeeper.batches import (
    get_batch,
    record_batch_event,
    require_active_batch,
    sync_batch_status,
)
from kilnkeeper.billing import create_charge, find_source_charge, void_charge
from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.glazes import get_recipe
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

METHODS = ("dip", "pour", "brush", "spray")
GLAZABLE_STATES = ("bisque_fired", "glazing")


@dataclass(frozen=True)
class GlazeApplication:
    id: int
    piece_id: int
    batch_id: int
    volume_ml: int
    coats: int
    method: str
    cost_cents: int
    applied_by: str
    applied_at: str
    voided_at: str | None
    voided_by: str | None
    void_reason: str | None

    @property
    def is_voided(self) -> bool:
        return self.voided_at is not None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "piece_id": self.piece_id,
            "batch_id": self.batch_id,
            "volume_ml": self.volume_ml,
            "coats": self.coats,
            "method": self.method,
            "cost_cents": self.cost_cents,
            "applied_by": self.applied_by,
            "applied_at": self.applied_at,
            "voided_at": self.voided_at,
            "voided_by": self.voided_by,
            "void_reason": self.void_reason,
        }


def _application_from_row(row: sqlite3.Row) -> GlazeApplication:
    return GlazeApplication(
        id=int(row["id"]),
        piece_id=int(row["piece_id"]),
        batch_id=int(row["batch_id"]),
        volume_ml=int(row["volume_ml"]),
        coats=int(row["coats"]),
        method=str(row["method"]),
        cost_cents=int(row["cost_cents"]),
        applied_by=str(row["applied_by"]),
        applied_at=str(row["applied_at"]),
        voided_at=row["voided_at"],
        voided_by=row["voided_by"],
        void_reason=row["void_reason"],
    )


def get_application(store: Store, application_id: int) -> GlazeApplication:
    row = store.one("SELECT * FROM glaze_applications WHERE id = ?", (application_id,))
    if row is None:
        raise NotFoundError(
            f"no glaze application with id {application_id}",
            details={"application_id": application_id},
        )
    return _application_from_row(row)


def list_applications(
    store: Store,
    *,
    piece_id: int | None = None,
    batch_id: int | None = None,
    include_voided: bool = False,
) -> list[GlazeApplication]:
    clauses: list[str] = []
    params: list[object] = []
    if piece_id is not None:
        clauses.append("piece_id = ?")
        params.append(piece_id)
    if batch_id is not None:
        clauses.append("batch_id = ?")
        params.append(batch_id)
    if not include_voided:
        clauses.append("voided_at IS NULL")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store.all(f"SELECT * FROM glaze_applications{where} ORDER BY id", params)
    return [_application_from_row(row) for row in rows]


def _half_up(numerator: int, denominator: int) -> int:
    return (2 * numerator + denominator) // (2 * denominator)


def apply_glaze(
    store: Store,
    *,
    piece_id: int,
    batch_id: int,
    volume_ml: int,
    actor: str,
    coats: int = 1,
    method: str = "dip",
    on: date | None = None,
) -> GlazeApplication:
    actor = require_actor(actor)
    if volume_ml <= 0:
        raise ValidationError("glaze volume must be greater than zero")
    if coats < 1:
        raise ValidationError("coats must be at least 1")
    if method not in METHODS:
        raise ValidationError(f"method must be one of {METHODS}, got {method!r}")
    today = on or now_utc().date()
    with store.transaction():
        piece = get_piece(store, piece_id)
        if piece.state not in GLAZABLE_STATES:
            raise StateTransitionError(
                f"glaze can only be applied to bisque-fired ware;"
                f" piece {piece_id} is {piece.state!r}",
                details={"piece_id": piece_id, "state": piece.state},
            )
        batch = get_batch(store, batch_id)
        require_active_batch(batch)
        if batch.is_expired(today):
            raise ConflictError(
                f"glaze batch {batch_id} expired on {batch.expires_on};"
                " discard it or extend its expiry with a note",
                details={"batch_id": batch_id, "expires_on": batch.expires_on},
            )
        if volume_ml > batch.remaining_volume_ml:
            raise InsufficientStockError(
                f"batch {batch_id} has {batch.remaining_volume_ml} ml left,"
                f" {volume_ml} ml requested",
                details={
                    "batch_id": batch_id,
                    "available_ml": batch.remaining_volume_ml,
                    "requested_ml": volume_ml,
                },
            )
        recipe = get_recipe(store, batch.recipe_id)
        cost_cents = _half_up(batch.cost_cents * volume_ml, batch.initial_volume_ml)
        cursor = store.execute(
            "INSERT INTO glaze_applications (piece_id, batch_id, volume_ml, coats,"
            " method, cost_cents, applied_by, applied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                piece_id,
                batch_id,
                volume_ml,
                coats,
                method,
                cost_cents,
                actor,
                format_instant(now_utc()),
            ),
        )
        application_id = int(cursor.lastrowid or 0)
        record_batch_event(
            store,
            batch_id=batch_id,
            kind="application",
            volume_ml=-volume_ml,
            actor=actor,
            source_type="glaze_application",
            source_id=application_id,
        )
        sync_batch_status(store, batch)
        if piece.state == "bisque_fired":
            transition_piece(store, piece_id, "glazing", actor=actor, note="glaze applied")
        if recipe.charge_markup_percent > 0:
            charge_cents = _half_up(cost_cents * (100 + recipe.charge_markup_percent), 100)
            if charge_cents > 0:
                create_charge(
                    store,
                    member_id=piece.member_id,
                    kind="glaze",
                    amount_cents=charge_cents,
                    description=f"Glaze {recipe.name} v{recipe.version} on piece {piece_id}",
                    actor=actor,
                    source_type="glaze_application",
                    source_id=application_id,
                )
        store.audit(
            actor=actor,
            action="glaze.applied",
            entity="glaze_application",
            entity_id=application_id,
            detail={"piece_id": piece_id, "batch_id": batch_id, "cost_cents": cost_cents},
        )
        return get_application(store, application_id)


def void_application(
    store: Store, application_id: int, *, actor: str, reason: str
) -> GlazeApplication:
    """Void a mis-recorded application; volume is not returned."""
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("voiding a glaze application needs a reason")
    with store.transaction():
        application = get_application(store, application_id)
        if application.is_voided:
            raise ConflictError(f"glaze application {application_id} is already voided")
        piece = get_piece(store, application.piece_id)
        if piece.state not in GLAZABLE_STATES:
            raise StateTransitionError(
                f"piece {piece.id} is {piece.state!r}; glaze applications can only"
                " be voided before the piece is queued for firing",
                details={"piece_id": piece.id, "state": piece.state},
            )
        store.execute(
            "UPDATE glaze_applications SET voided_at = ?, voided_by = ?,"
            " void_reason = ? WHERE id = ?",
            (format_instant(now_utc()), actor, reason.strip(), application_id),
        )
        charge = find_source_charge(
            store, source_type="glaze_application", source_id=application_id, kind="glaze"
        )
        if charge is not None and not charge.is_voided:
            void_charge(store, charge.id, actor=actor, reason=reason)
        store.audit(
            actor=actor,
            action="glaze.application_voided",
            entity="glaze_application",
            entity_id=application_id,
            detail={"reason": reason.strip()},
        )
        return get_application(store, application_id)
