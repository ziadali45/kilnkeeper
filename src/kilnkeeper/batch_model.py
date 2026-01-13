"""Glaze batch record, events and read queries.

Split from :mod:`kilnkeeper.batches` (mixing and batch events);
``batches`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from datetime import date

from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

BATCH_STATUSES = ("active", "depleted", "discarded")
EVENT_KINDS = ("application", "waste", "adjust", "water_added", "discard")


@dataclass(frozen=True)
class GlazeBatch:
    id: int
    recipe_id: int
    dry_weight_mg: int
    water_ml: int
    initial_volume_ml: int
    remaining_volume_ml: int
    cost_cents: int
    specific_gravity_milli: int | None
    status: str
    mixed_by: str
    mixed_at: str
    expires_on: str | None
    discarded_at: str | None
    discard_reason: str | None
    request_id: str | None = None

    def is_expired(self, on: date) -> bool:
        return self.expires_on is not None and date.fromisoformat(self.expires_on) < on

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class BatchEvent:
    id: int
    batch_id: int
    kind: str
    volume_ml: int
    source_type: str | None
    source_id: int | None
    note: str
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def remaining_volume_ml(store: Store, batch_id: int, initial_volume_ml: int) -> int:
    delta = store.scalar(
        "SELECT COALESCE(SUM(volume_ml), 0) FROM glaze_batch_events WHERE batch_id = ?",
        (batch_id,),
    )
    return initial_volume_ml + (delta if isinstance(delta, int) else 0)


def _batch_from_row(store: Store, row: sqlite3.Row) -> GlazeBatch:
    batch_id = int(row["id"])
    initial = int(row["initial_volume_ml"])
    keys = row.keys()
    remaining = (
        initial + int(row["volume_delta"])
        if "volume_delta" in keys
        else remaining_volume_ml(store, batch_id, initial)
    )
    return GlazeBatch(
        id=batch_id,
        recipe_id=int(row["recipe_id"]),
        dry_weight_mg=int(row["dry_weight_mg"]),
        water_ml=int(row["water_ml"]),
        initial_volume_ml=initial,
        remaining_volume_ml=remaining,
        cost_cents=int(row["cost_cents"]),
        specific_gravity_milli=row["specific_gravity_milli"],
        status=str(row["status"]),
        mixed_by=str(row["mixed_by"]),
        mixed_at=str(row["mixed_at"]),
        expires_on=row["expires_on"],
        discarded_at=row["discarded_at"],
        discard_reason=row["discard_reason"],
        request_id=row["request_id"],
    )


def get_batch(store: Store, batch_id: int) -> GlazeBatch:
    return _batch_from_row(store, get_or_404(store, "glaze batch", batch_id))


def list_batches(
    store: Store, *, status: str | None = None, limit: int | None = None, offset: int = 0
) -> list[GlazeBatch]:
    builder = ClauseBuilder().choice("status", status, BATCH_STATUSES)
    page, page_params = page_clause(limit, offset)
    sql = (
        "SELECT glaze_batches.*, COALESCE(SUM(events.volume_ml), 0) AS volume_delta"
        " FROM glaze_batches LEFT JOIN glaze_batch_events events"
        " ON events.batch_id = glaze_batches.id"
        f"{builder.where()} GROUP BY glaze_batches.id ORDER BY glaze_batches.id{page}"
    )
    rows = store.all(sql, [*builder.params, *page_params])
    return [_batch_from_row(store, row) for row in rows]


def batch_events(
    store: Store, batch_id: int, *, limit: int | None = None, offset: int = 0
) -> list[BatchEvent]:
    get_batch(store, batch_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM glaze_batch_events WHERE batch_id = ? ORDER BY id{page}",
        (batch_id, *page_params),
    )
    return [
        BatchEvent(
            id=int(row["id"]),
            batch_id=int(row["batch_id"]),
            kind=str(row["kind"]),
            volume_ml=int(row["volume_ml"]),
            source_type=row["source_type"],
            source_id=row["source_id"],
            note=str(row["note"]),
            created_by=str(row["created_by"]),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]
