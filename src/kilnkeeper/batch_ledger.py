"""Batch volume ledger operations: water, measurement, waste, discard.

The bucket is a physical thing that evaporates, gets topped up, spills
and eventually goes off. Every change to its volume is a signed event
so the remaining volume is always derived and explainable; status
flips between active and depleted from that derived number, and
discarding writes the remainder off with a reason instead of quietly
deleting the bucket from the books.
"""

from __future__ import annotations

from datetime import date

from kilnkeeper.batches import (
    GlazeBatch,
    get_batch,
    record_batch_event,
    require_active_batch,
    sync_batch_status,
)
from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    ValidationError,
    require_actor,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def add_water(
    store: Store,
    batch_id: int,
    *,
    volume_ml: int,
    actor: str,
    specific_gravity_milli: int | None = None,
    note: str = "",
) -> GlazeBatch:
    """Top a batch up with water; revives a depleted bucket."""
    actor = require_actor(actor)
    if volume_ml <= 0:
        raise ValidationError("water volume must be greater than zero")
    if specific_gravity_milli is not None and specific_gravity_milli <= 0:
        raise ValidationError("specific_gravity_milli must be greater than zero")
    with store.transaction():
        batch = get_batch(store, batch_id)
        if batch.status == "discarded":
            raise ConflictError(f"glaze batch {batch_id} is discarded")
        record_batch_event(
            store,
            batch_id=batch_id,
            kind="water_added",
            volume_ml=volume_ml,
            actor=actor,
            note=note,
        )
        if specific_gravity_milli is not None:
            store.execute(
                "UPDATE glaze_batches SET water_ml = water_ml + ?,"
                " specific_gravity_milli = ? WHERE id = ?",
                (volume_ml, specific_gravity_milli, batch_id),
            )
        else:
            store.execute(
                "UPDATE glaze_batches SET water_ml = water_ml + ? WHERE id = ?",
                (volume_ml, batch_id),
            )
        store.audit(
            actor=actor,
            action="glaze.batch_water_added",
            entity="glaze_batch",
            entity_id=batch_id,
            detail={"volume_ml": volume_ml},
        )
        return sync_batch_status(store, batch)


def adjust_batch_volume(
    store: Store, batch_id: int, *, measured_ml: int, note: str, actor: str
) -> GlazeBatch:
    """Correct the ledger to a measured bucket volume; note mandatory."""
    actor = require_actor(actor)
    if measured_ml < 0:
        raise ValidationError("measured volume must not be negative")
    if not note.strip():
        raise ValidationError("a volume adjustment needs a note")
    with store.transaction():
        batch = get_batch(store, batch_id)
        if batch.status == "discarded":
            raise ConflictError(f"glaze batch {batch_id} is discarded")
        delta = measured_ml - batch.remaining_volume_ml
        if delta == 0:
            raise ValidationError("measured volume matches the ledger; nothing to adjust")
        record_batch_event(
            store, batch_id=batch_id, kind="adjust", volume_ml=delta, actor=actor, note=note
        )
        store.audit(
            actor=actor,
            action="glaze.batch_adjusted",
            entity="glaze_batch",
            entity_id=batch_id,
            detail={"measured_ml": measured_ml, "delta_ml": delta},
        )
        return sync_batch_status(store, batch)


def waste_batch_volume(
    store: Store, batch_id: int, *, volume_ml: int, note: str, actor: str
) -> GlazeBatch:
    """Write off spilled or contaminated glaze; note mandatory."""
    actor = require_actor(actor)
    if volume_ml <= 0:
        raise ValidationError("waste volume must be greater than zero")
    if not note.strip():
        raise ValidationError("recording batch waste needs a note")
    with store.transaction():
        batch = get_batch(store, batch_id)
        require_active_batch(batch)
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
        record_batch_event(
            store, batch_id=batch_id, kind="waste", volume_ml=-volume_ml, actor=actor, note=note
        )
        store.audit(
            actor=actor,
            action="glaze.batch_wasted",
            entity="glaze_batch",
            entity_id=batch_id,
            detail={"volume_ml": volume_ml},
        )
        return sync_batch_status(store, batch)


def discard_batch(store: Store, batch_id: int, *, reason: str, actor: str) -> GlazeBatch:
    """Discard a batch, writing off whatever volume remains."""
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("discarding a batch needs a reason")
    with store.transaction():
        batch = get_batch(store, batch_id)
        if batch.status == "discarded":
            raise ConflictError(f"glaze batch {batch_id} is already discarded")
        record_batch_event(
            store,
            batch_id=batch_id,
            kind="discard",
            volume_ml=-batch.remaining_volume_ml,
            actor=actor,
            note=reason,
        )
        store.execute(
            "UPDATE glaze_batches SET status = 'discarded', discarded_at = ?,"
            " discard_reason = ? WHERE id = ?",
            (format_instant(now_utc()), reason.strip(), batch_id),
        )
        store.audit(
            actor=actor,
            action="glaze.batch_discarded",
            entity="glaze_batch",
            entity_id=batch_id,
            detail={"written_off_ml": batch.remaining_volume_ml, "reason": reason.strip()},
        )
        return get_batch(store, batch_id)


def extend_batch_expiry(
    store: Store,
    batch_id: int,
    *,
    expires_on: date,
    note: str,
    actor: str,
    today: date | None = None,
) -> GlazeBatch:
    """Extend (or first set) a batch expiry, with the reason on record."""
    actor = require_actor(actor)
    if not note.strip():
        raise ValidationError("extending a batch expiry needs a note")
    if expires_on < (today or now_utc().date()):
        raise ValidationError(f"new expiry {expires_on} is in the past")
    with store.transaction():
        batch = get_batch(store, batch_id)
        if batch.status == "discarded":
            raise ConflictError(f"glaze batch {batch_id} is discarded")
        if batch.expires_on is not None and expires_on <= date.fromisoformat(batch.expires_on):
            raise ValidationError(
                f"new expiry {expires_on} must be after current expiry {batch.expires_on}"
            )
        store.execute(
            "UPDATE glaze_batches SET expires_on = ? WHERE id = ?",
            (expires_on.isoformat(), batch_id),
        )
        store.audit(
            actor=actor,
            action="glaze.batch_expiry_extended",
            entity="glaze_batch",
            entity_id=batch_id,
            detail={"from": batch.expires_on, "to": expires_on.isoformat(), "note": note.strip()},
        )
        return get_batch(store, batch_id)
