"""Glaze batches: one physical bucket mixed from a recipe version.

Mixing is atomic and exact. Base ingredients are allocated integer
milligrams by largest remainder so they sum to the dry base weight to
the milligram; additions are allocated over-and-above the same way.
Every ingredient's stock is pre-checked before anything is consumed —
a short ingredient means nothing is consumed and no batch exists, with
every shortage listed at once so the desk orders once, not per retry.
Batch cost is the sum of the weighted-average values consumed. The
remaining volume is a derived ledger: initial volume plus signed
events (applications and waste negative, water top-ups positive).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    ValidationError,
    require_actor,
)
from kilnkeeper.glazes import GlazeRecipe, get_recipe
from kilnkeeper.materials import consume_material, get_material, stock_balance_mg
from kilnkeeper.money import split_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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
        return {
            "id": self.id,
            "recipe_id": self.recipe_id,
            "dry_weight_mg": self.dry_weight_mg,
            "water_ml": self.water_ml,
            "initial_volume_ml": self.initial_volume_ml,
            "remaining_volume_ml": self.remaining_volume_ml,
            "cost_cents": self.cost_cents,
            "specific_gravity_milli": self.specific_gravity_milli,
            "status": self.status,
            "mixed_by": self.mixed_by,
            "mixed_at": self.mixed_at,
            "expires_on": self.expires_on,
            "discarded_at": self.discarded_at,
            "discard_reason": self.discard_reason,
            "request_id": self.request_id,
        }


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
        return {
            "id": self.id,
            "batch_id": self.batch_id,
            "kind": self.kind,
            "volume_ml": self.volume_ml,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "note": self.note,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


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


def ingredient_milligrams(recipe: GlazeRecipe, dry_weight_mg: int) -> dict[int, int]:
    """Exact milligrams per material; base sums to the dry weight.

    A material used as both base and addition is combined into one
    amount, because stock consumption is sourced per material.
    """
    amounts: dict[int, int] = {}

    def add(material_id: int, milligrams: int) -> None:
        if milligrams <= 0:
            raise ValidationError(
                f"dry weight {dry_weight_mg} mg is too small: an ingredient"
                " would allocate zero milligrams and silently vanish"
                " from the batch; mix a larger batch",
                details={"material_id": material_id, "dry_weight_mg": dry_weight_mg},
            )
        amounts[material_id] = amounts.get(material_id, 0) + milligrams

    base = [i for i in recipe.ingredients if i.role == "base"]
    for ingredient, milligrams in zip(
        base, split_cents(dry_weight_mg, [i.basis_points for i in base]), strict=True
    ):
        add(ingredient.material_id, milligrams)
    additions = [i for i in recipe.ingredients if i.role == "addition"]
    if additions:
        total_bp = sum(i.basis_points for i in additions)
        total_mg = (2 * dry_weight_mg * total_bp + 10_000) // 20_000
        shares = (
            split_cents(total_mg, [i.basis_points for i in additions])
            if total_mg > 0
            else [0] * len(additions)
        )
        for ingredient, milligrams in zip(additions, shares, strict=True):
            add(ingredient.material_id, milligrams)
    return amounts


def mix_batch(
    store: Store,
    recipe_id: int,
    *,
    dry_weight_mg: int,
    water_ml: int,
    initial_volume_ml: int,
    actor: str,
    specific_gravity_milli: int | None = None,
    expires_on: date | None = None,
    today: date | None = None,
    allow_superseded: bool = False,
    allow_retired_materials: bool = False,
    request_id: str | None = None,
) -> GlazeBatch:
    actor = require_actor(actor)
    if request_id is not None and not request_id.strip():
        raise ValidationError("request_id must not be blank")
    if expires_on is not None and expires_on < (today or now_utc().date()):
        raise ValidationError(
            f"expires_on {expires_on} is in the past; a batch cannot be born expired"
        )
    if dry_weight_mg <= 0:
        raise ValidationError("dry_weight_mg must be greater than zero")
    if water_ml < 0:
        raise ValidationError("water_ml must not be negative")
    if initial_volume_ml <= 0:
        raise ValidationError("initial_volume_ml must be greater than zero")
    if specific_gravity_milli is not None and specific_gravity_milli <= 0:
        raise ValidationError("specific_gravity_milli must be greater than zero")
    with store.transaction():
        if request_id is not None:
            existing_row = store.one(
                "SELECT * FROM glaze_batches WHERE request_id = ?", (request_id,)
            )
            if existing_row is not None:
                existing = _batch_from_row(store, existing_row)
                if (
                    existing.recipe_id,
                    existing.dry_weight_mg,
                    existing.water_ml,
                    existing.initial_volume_ml,
                ) != (recipe_id, dry_weight_mg, water_ml, initial_volume_ml):
                    raise ConflictError(
                        f"request_id {request_id!r} was already used with different terms",
                        details={"batch_id": existing.id},
                    )
                return existing
        recipe = get_recipe(store, recipe_id)
        if not allow_superseded:
            latest = store.one(
                "SELECT MAX(version) AS v FROM glaze_recipes WHERE name = ?", (recipe.name,)
            )
            if latest is not None and int(latest["v"]) > recipe.version:
                raise ConflictError(
                    f"recipe {recipe.name!r} v{recipe.version} is superseded by"
                    f" v{int(latest['v'])}; pass allow_superseded to mix it anyway",
                    details={"recipe_id": recipe_id, "latest_version": int(latest["v"])},
                )
        amounts = ingredient_milligrams(recipe, dry_weight_mg)
        shortages: list[dict[str, object]] = []
        for material_id, milligrams in sorted(amounts.items()):
            material = get_material(store, material_id)
            if material.status == "retired" and not allow_retired_materials:
                raise ConflictError(
                    f"material {material.name!r} is retired; pass"
                    " allow_retired_materials to use up its stock anyway",
                    details={"material_id": material_id},
                )
            available = stock_balance_mg(store, material_id)
            if milligrams > available:
                shortages.append(
                    {
                        "material_id": material_id,
                        "available_mg": available,
                        "requested_mg": milligrams,
                    }
                )
        if shortages:
            raise InsufficientStockError(
                "not enough stock to mix this batch; nothing was consumed",
                details={"shortages": shortages},
            )
        cursor = store.execute(
            "INSERT INTO glaze_batches (recipe_id, dry_weight_mg, water_ml,"
            " initial_volume_ml, cost_cents, specific_gravity_milli, status,"
            " mixed_by, mixed_at, expires_on, request_id)"
            " VALUES (?, ?, ?, ?, 0, ?, 'active', ?, ?, ?, ?)",
            (
                recipe_id,
                dry_weight_mg,
                water_ml,
                initial_volume_ml,
                specific_gravity_milli,
                actor,
                format_instant(now_utc()),
                expires_on.isoformat() if expires_on else None,
                request_id,
            ),
        )
        batch_id = int(cursor.lastrowid or 0)
        cost_cents = 0
        for material_id, milligrams in sorted(amounts.items()):
            movement = consume_material(
                store,
                material_id,
                amount_mg=milligrams,
                actor=actor,
                source_type="glaze_batch",
                source_id=batch_id,
            )
            cost_cents += -movement.value_cents
        store.execute(
            "UPDATE glaze_batches SET cost_cents = ? WHERE id = ?", (cost_cents, batch_id)
        )
        store.audit(
            actor=actor,
            action="glaze.batch_mixed",
            entity="glaze_batch",
            entity_id=batch_id,
            detail={
                "recipe_id": recipe_id,
                "dry_weight_mg": dry_weight_mg,
                "cost_cents": cost_cents,
                "allow_superseded": allow_superseded,
                "allow_retired_materials": allow_retired_materials,
            },
        )
        return get_batch(store, batch_id)


def require_active_batch(batch: GlazeBatch) -> None:
    if batch.status != "active":
        raise ConflictError(
            f"glaze batch {batch.id} is {batch.status}",
            details={"batch_id": batch.id, "status": batch.status},
        )


def record_batch_event(
    store: Store,
    *,
    batch_id: int,
    kind: str,
    volume_ml: int,
    actor: str,
    note: str = "",
    source_type: str | None = None,
    source_id: int | None = None,
) -> BatchEvent:
    signs = {"application": -1, "waste": -1, "water_added": 1}
    if kind not in (*signs, "adjust", "discard"):
        raise ValidationError(f"batch event kind is not recognised: {kind!r}")
    if kind in signs and (volume_ml > 0) != (signs[kind] > 0):
        raise ValidationError(f"a {kind} batch event must be signed accordingly")
    if kind == "adjust" and volume_ml == 0:
        raise ValidationError("a zero volume adjustment explains nothing")
    if kind == "discard" and volume_ml > 0:
        raise ValidationError("a discard batch event cannot add volume")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    batch = get_batch(store, batch_id)
    if batch.remaining_volume_ml + volume_ml < 0:
        raise ValidationError(
            f"batch {batch_id} has {batch.remaining_volume_ml} ml left;"
            f" event of {volume_ml} ml would drive it negative"
        )
    cursor = store.execute(
        "INSERT INTO glaze_batch_events (batch_id, kind, volume_ml, source_type,"
        " source_id, note, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            batch_id,
            kind,
            volume_ml,
            source_type,
            source_id,
            note.strip(),
            actor,
            format_instant(now_utc()),
        ),
    )
    event_id = int(cursor.lastrowid or 0)
    row = store.one("SELECT * FROM glaze_batch_events WHERE id = ?", (event_id,))
    assert row is not None  # just inserted in this transaction
    return BatchEvent(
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


def sync_batch_status(store: Store, batch: GlazeBatch) -> GlazeBatch:
    """Flip active<->depleted from the derived remaining volume."""
    fresh = get_batch(store, batch.id)
    if fresh.status == "discarded":
        return fresh
    wanted = "depleted" if fresh.remaining_volume_ml <= 0 else "active"
    if wanted != fresh.status:
        store.execute("UPDATE glaze_batches SET status = ? WHERE id = ?", (wanted, fresh.id))
        fresh = get_batch(store, fresh.id)
    return fresh
