"""Applying glaze to pieces, and undoing a mis-recorded application.

Only bisque-fired ware takes glaze: the first application moves the
piece to ``glazing`` in the same transaction, later applications layer
on top. Application cost is allocated cumulatively: after each
application, allocated cost equals batch cost times allocated volume
over allocated-plus-remaining volume, rounded half-up. Diluting a
batch therefore lowers the cost of later millilitres, total allocated
cost can never exceed batch cost, and many tiny applications sum to
the same cost as one large one. Charging the member is opt-in per recipe via its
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
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.glazes import get_recipe
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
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
    request_id: str | None = None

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
            "request_id": self.request_id,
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
        request_id=row["request_id"],
    )


def get_application(store: Store, application_id: int) -> GlazeApplication:
    return _application_from_row(get_or_404(store, "glaze application", application_id))


def list_applications(
    store: Store,
    *,
    piece_id: int | None = None,
    batch_id: int | None = None,
    include_voided: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[GlazeApplication]:
    builder = ClauseBuilder().eq("piece_id", piece_id).eq("batch_id", batch_id)
    if not include_voided:
        builder.raw("voided_at IS NULL")
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM glaze_applications{builder.where()} ORDER BY id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_application_from_row(row) for row in rows]


def _half_up(numerator: int, denominator: int) -> int:
    return (2 * numerator + denominator) // (2 * denominator)


def _allocated(store: Store, batch_id: int) -> tuple[int, int, int]:
    """(allocated ml, allocated cost, live allocated cost) for a batch.

    Voided applications still count as allocated: their volume left the
    bucket and their cost is sunk, so later members do not re-pay it.
    """
    row = store.one(
        "SELECT COALESCE(SUM(volume_ml), 0) AS ml,"
        " COALESCE(SUM(cost_cents), 0) AS cost,"
        " COALESCE(SUM(CASE WHEN voided_at IS NULL THEN cost_cents ELSE 0 END), 0) AS live_cost"
        " FROM glaze_applications WHERE batch_id = ?",
        (batch_id,),
    )
    assert row is not None  # aggregate always returns one row
    return int(row["ml"]), int(row["cost"]), int(row["live_cost"])


def _application_cost(
    store: Store, *, batch_id: int, batch_cost_cents: int, remaining_ml: int, volume_ml: int
) -> int:
    allocated_ml, allocated_cost, _live = _allocated(store, batch_id)
    total_ml = allocated_ml + remaining_ml
    if total_ml <= 0:
        return 0
    target = _half_up(batch_cost_cents * (allocated_ml + volume_ml), total_ml)
    return max(0, min(target - allocated_cost, batch_cost_cents - allocated_cost))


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
    request_id: str | None = None,
) -> GlazeApplication:
    actor = require_actor(actor)
    if request_id is not None and not request_id.strip():
        raise ValidationError("request_id must not be blank")
    if volume_ml <= 0:
        raise ValidationError("glaze volume must be greater than zero")
    if not 1 <= coats <= 10:
        raise ValidationError("coats must be between 1 and 10")
    if method not in METHODS:
        raise ValidationError(f"method must be one of {METHODS}, got {method!r}")
    today = on or now_utc().date()
    if today > now_utc().date():
        raise ValidationError("glaze cannot be applied on a future date")
    with store.transaction():
        if request_id is not None:
            existing_row = store.one(
                "SELECT * FROM glaze_applications WHERE request_id = ?", (request_id,)
            )
            if existing_row is not None:
                existing = _application_from_row(existing_row)
                if (
                    existing.piece_id,
                    existing.batch_id,
                    existing.volume_ml,
                    existing.coats,
                    existing.method,
                ) != (piece_id, batch_id, volume_ml, coats, method):
                    raise ConflictError(
                        f"request_id {request_id!r} was already used with different terms",
                        details={"application_id": existing.id},
                    )
                return existing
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
        cost_cents = _application_cost(
            store,
            batch_id=batch_id,
            batch_cost_cents=batch.cost_cents,
            remaining_ml=batch.remaining_volume_ml,
            volume_ml=volume_ml,
        )
        cursor = store.execute(
            "INSERT INTO glaze_applications (piece_id, batch_id, volume_ml, coats,"
            " method, cost_cents, applied_by, applied_at, request_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                piece_id,
                batch_id,
                volume_ml,
                coats,
                method,
                cost_cents,
                actor,
                format_instant(now_utc()),
                request_id,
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
            # Cumulative like cost: fragmented applications charge the
            # same total as one application of the combined volume.
            # The application row is already inserted, so live cost
            # includes this application's cost.
            _ml, _cost, live_cost_total = _allocated(store, batch_id)
            charged_row = store.one(
                "SELECT COALESCE(SUM(charges.amount_cents), 0) AS charged"
                " FROM charges JOIN glaze_applications"
                " ON charges.source_type = 'glaze_application'"
                " AND charges.source_id = glaze_applications.id"
                " WHERE glaze_applications.batch_id = ? AND charges.kind = 'glaze'"
                " AND charges.voided_at IS NULL",
                (batch_id,),
            )
            assert charged_row is not None
            target_charge = _half_up(live_cost_total * (100 + recipe.charge_markup_percent), 100)
            charge_cents = max(0, target_charge - int(charged_row["charged"]))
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
        live = store.one(
            "SELECT COUNT(*) AS n FROM glaze_applications WHERE piece_id = ? AND voided_at IS NULL",
            (piece.id,),
        )
        if piece.state == "glazing" and live is not None and int(live["n"]) == 0:
            transition_piece(
                store,
                piece.id,
                "bisque_fired",
                actor=actor,
                note="last glaze application voided",
            )
        store.audit(
            actor=actor,
            action="glaze.application_voided",
            entity="glaze_application",
            entity_id=application_id,
            detail={"reason": reason.strip()},
        )
        return get_application(store, application_id)
