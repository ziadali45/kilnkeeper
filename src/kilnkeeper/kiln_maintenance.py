"""Kiln element maintenance: derived wear, service records, overrides.

Element wear is never a stored counter. A profile sets the firing
interval and a baseline watermark (the highest load id that does not
count, plus any firings the elements already had when tracking
started); wear is the unloaded loads after the watermark. An element
change moves the watermark to the current maximum load id, so history
before it stops counting without deleting anything.

Status is ``unknown`` without a profile — never silently ``ok`` —
``ok`` below the warn threshold, ``due_soon`` at/above it, and
``overdue`` at/above the interval. Overdue kilns refuse new loads
unless the desk records a reasoned override for that load.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.query import page_clause
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

SERVICE_KINDS = ("element_change", "inspection", "repair", "cleaning")


@dataclass(frozen=True)
class MaintenanceProfile:
    id: int
    kiln_resource_id: int
    element_interval_firings: int
    warn_percent: int
    baseline_load_id: int
    baseline_firings: int

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kiln_resource_id": self.kiln_resource_id,
            "element_interval_firings": self.element_interval_firings,
            "warn_percent": self.warn_percent,
            "baseline_load_id": self.baseline_load_id,
            "baseline_firings": self.baseline_firings,
        }


def _profile_from_row(row: sqlite3.Row) -> MaintenanceProfile:
    return MaintenanceProfile(
        id=int(row["id"]),
        kiln_resource_id=int(row["kiln_resource_id"]),
        element_interval_firings=int(row["element_interval_firings"]),
        warn_percent=int(row["warn_percent"]),
        baseline_load_id=int(row["baseline_load_id"]),
        baseline_firings=int(row["baseline_firings"]),
    )


def get_profile(store: Store, kiln_resource_id: int) -> MaintenanceProfile | None:
    row = store.one(
        "SELECT * FROM kiln_maintenance_profiles WHERE kiln_resource_id = ?",
        (kiln_resource_id,),
    )
    return None if row is None else _profile_from_row(row)


def set_profile(
    store: Store,
    kiln_resource_id: int,
    *,
    element_interval_firings: int,
    actor: str,
    warn_percent: int = 80,
    baseline_firings: int | None = None,
) -> MaintenanceProfile:
    """Create or update a kiln's profile. The baseline watermark is
    set at creation to the newest load, so firings before tracking
    began never count; ``baseline_firings`` records wear the elements
    already had. Updating keeps the watermark, and keeps the baseline
    unless a new one is given explicitly."""
    actor = require_actor(actor)
    if element_interval_firings <= 0:
        raise ValidationError("element interval must be greater than zero")
    if not 1 <= warn_percent <= 100:
        raise ValidationError("warn percent must be between 1 and 100")
    if baseline_firings is not None and baseline_firings < 0:
        raise ValidationError("baseline firings must not be negative")
    stamp = format_instant(now_utc())
    with store.transaction():
        kiln = get_resource(store, kiln_resource_id)
        if kiln.kind != "kiln":
            raise ValidationError(f"resource {kiln_resource_id} is a {kiln.kind}, not a kiln")
        existing = get_profile(store, kiln_resource_id)
        if existing is None:
            watermark = store.scalar(
                "SELECT COALESCE(MAX(id), 0) FROM kiln_loads WHERE kiln_resource_id = ?",
                (kiln_resource_id,),
            )
            store.execute(
                "INSERT INTO kiln_maintenance_profiles (kiln_resource_id,"
                " element_interval_firings, warn_percent, baseline_load_id,"
                " baseline_firings, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    kiln_resource_id,
                    element_interval_firings,
                    warn_percent,
                    watermark if isinstance(watermark, int) else 0,
                    baseline_firings or 0,
                    actor,
                    stamp,
                    stamp,
                ),
            )
        else:
            store.execute(
                "UPDATE kiln_maintenance_profiles SET element_interval_firings = ?,"
                " warn_percent = ?, baseline_firings = ?, updated_at = ?"
                " WHERE kiln_resource_id = ?",
                (
                    element_interval_firings,
                    warn_percent,
                    existing.baseline_firings if baseline_firings is None else baseline_firings,
                    stamp,
                    kiln_resource_id,
                ),
            )
        store.audit(
            actor=actor,
            action="kiln.maintenance_profile_set",
            entity="resource",
            entity_id=kiln_resource_id,
            detail={"element_interval_firings": element_interval_firings},
        )
        profile = get_profile(store, kiln_resource_id)
        assert profile is not None
        return profile


@dataclass(frozen=True)
class KilnHealth:
    kiln_resource_id: int
    status: str  # unknown | ok | due_soon | overdue
    firings_since_service: int | None
    weighted_milli_firings: int | None
    hot_minutes: int | None
    element_interval_firings: int | None
    remaining_firings: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "kiln_resource_id": self.kiln_resource_id,
            "status": self.status,
            "firings_since_service": self.firings_since_service,
            "weighted_milli_firings": self.weighted_milli_firings,
            "hot_minutes": self.hot_minutes,
            "element_interval_firings": self.element_interval_firings,
            "remaining_firings": self.remaining_firings,
        }


def kiln_health(store: Store, kiln_resource_id: int) -> KilnHealth:
    """Derived wear: unloaded loads after the baseline watermark.

    The raw firing count is authoritative for status; the weighted
    figure (target temperature in milli-firings, so a 1000C glaze
    firing counts 1000 and a 600C bisque 600) and hot minutes are
    informational. Without a profile the status is ``unknown``."""
    get_resource(store, kiln_resource_id)
    profile = get_profile(store, kiln_resource_id)
    if profile is None:
        return KilnHealth(kiln_resource_id, "unknown", None, None, None, None, None)
    row = store.one(
        "SELECT COUNT(*) AS firings,"
        " COALESCE(SUM(p.target_temp_c), 0) AS weighted,"
        " COALESCE(SUM(CAST((julianday(l.ends_at) - julianday(l.starts_at))"
        "   * 1440 AS INTEGER)), 0) AS hot_minutes"
        " FROM kiln_loads l JOIN firing_programs p ON p.id = l.program_id"
        " WHERE l.kiln_resource_id = ? AND l.state = 'unloaded'"
        " AND l.id > ?",
        (kiln_resource_id, profile.baseline_load_id),
    )
    assert row is not None
    firings = profile.baseline_firings + int(row["firings"])
    interval = profile.element_interval_firings
    if firings >= interval:
        status = "overdue"
    elif firings * 100 >= interval * profile.warn_percent:
        status = "due_soon"
    else:
        status = "ok"
    return KilnHealth(
        kiln_resource_id=kiln_resource_id,
        status=status,
        firings_since_service=firings,
        weighted_milli_firings=int(row["weighted"]),
        hot_minutes=int(row["hot_minutes"]),
        element_interval_firings=interval,
        remaining_firings=max(interval - firings, 0),
    )


@dataclass(frozen=True)
class ServiceRecord:
    id: int
    kiln_resource_id: int
    kind: str
    performed_at: str
    resets_elements: bool
    notes: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kiln_resource_id": self.kiln_resource_id,
            "kind": self.kind,
            "performed_at": self.performed_at,
            "resets_elements": self.resets_elements,
            "notes": self.notes,
        }


def record_service(
    store: Store,
    kiln_resource_id: int,
    *,
    kind: str,
    actor: str,
    notes: str = "",
) -> ServiceRecord:
    """Record kiln service. An element change (or any record with
    ``resets_elements`` implied by that kind) moves the profile
    watermark to the newest load and zeroes baseline wear, so the
    derived count restarts without deleting load history."""
    actor = require_actor(actor)
    if kind not in SERVICE_KINDS:
        raise ValidationError(f"service kind must be one of {SERVICE_KINDS}, got {kind!r}")
    stamp = format_instant(now_utc())
    resets = kind == "element_change"
    with store.transaction():
        kiln = get_resource(store, kiln_resource_id)
        if kiln.kind != "kiln":
            raise ValidationError(f"resource {kiln_resource_id} is a {kiln.kind}, not a kiln")
        watermark = store.scalar(
            "SELECT COALESCE(MAX(id), 0) FROM kiln_loads WHERE kiln_resource_id = ?",
            (kiln_resource_id,),
        )
        watermark_id = watermark if isinstance(watermark, int) else 0
        cursor = store.execute(
            "INSERT INTO kiln_service_records (kiln_resource_id, kind, performed_at,"
            " resets_elements, baseline_load_id, notes, recorded_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                kiln_resource_id,
                kind,
                stamp,
                1 if resets else 0,
                watermark_id if resets else None,
                notes.strip(),
                actor,
                stamp,
            ),
        )
        record_id = int(cursor.lastrowid or 0)
        if resets and get_profile(store, kiln_resource_id) is not None:
            store.execute(
                "UPDATE kiln_maintenance_profiles SET baseline_load_id = ?,"
                " baseline_firings = 0, updated_at = ? WHERE kiln_resource_id = ?",
                (watermark_id, stamp, kiln_resource_id),
            )
        store.audit(
            actor=actor,
            action="kiln.service_recorded",
            entity="resource",
            entity_id=kiln_resource_id,
            detail={"kind": kind, "resets_elements": resets},
        )
        row = store.one("SELECT * FROM kiln_service_records WHERE id = ?", (record_id,))
        assert row is not None
        return ServiceRecord(
            id=int(row["id"]),
            kiln_resource_id=int(row["kiln_resource_id"]),
            kind=str(row["kind"]),
            performed_at=str(row["performed_at"]),
            resets_elements=bool(row["resets_elements"]),
            notes=str(row["notes"]),
        )


def check_kiln_usable(
    store: Store,
    kiln_resource_id: int,
    *,
    load_id: int | None,
    actor: str,
    override_reason: str = "",
) -> KilnHealth:
    """Refuse an overdue kiln unless a reasoned override is recorded
    for this load. ``unknown`` and ``due_soon`` never block; the
    caller surfaces due-soon as a warning. One override row per load
    (unique), so planning with an override covers starting it."""
    health = kiln_health(store, kiln_resource_id)
    if health.status != "overdue":
        return health
    if load_id is not None:
        existing = store.one(
            "SELECT id FROM kiln_maintenance_overrides WHERE load_id = ?", (load_id,)
        )
        if existing is not None:
            return health
    if not override_reason.strip():
        raise ConflictError(
            f"kiln {kiln_resource_id} is overdue for element service"
            f" ({health.firings_since_service} firings); service it or"
            " pass an override reason",
            details={
                "kiln_resource_id": kiln_resource_id,
                "firings_since_service": health.firings_since_service,
                "element_interval_firings": health.element_interval_firings,
            },
        )
    if load_id is None:
        raise ConflictError("an override must attach to a planned load")
    actor = require_actor(actor)
    store.execute(
        "INSERT INTO kiln_maintenance_overrides (load_id, kiln_resource_id, reason,"
        " firings_since_service, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            load_id,
            kiln_resource_id,
            override_reason.strip(),
            health.firings_since_service or 0,
            actor,
            format_instant(now_utc()),
        ),
    )
    store.audit(
        actor=actor,
        action="kiln.maintenance_overridden",
        entity="kiln_load",
        entity_id=load_id,
        detail={"kiln_resource_id": kiln_resource_id, "reason": override_reason.strip()},
    )
    return health


def list_service_records(
    store: Store, kiln_resource_id: int, *, limit: int | None = None, offset: int = 0
) -> list[ServiceRecord]:
    get_resource(store, kiln_resource_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        "SELECT * FROM kiln_service_records WHERE kiln_resource_id = ?"
        f" ORDER BY performed_at DESC, id DESC{page}",
        [kiln_resource_id, *page_params],
    )
    return [
        ServiceRecord(
            id=int(row["id"]),
            kiln_resource_id=int(row["kiln_resource_id"]),
            kind=str(row["kind"]),
            performed_at=str(row["performed_at"]),
            resets_elements=bool(row["resets_elements"]),
            notes=str(row["notes"]),
        )
        for row in rows
    ]


def all_kiln_health(store: Store) -> list[KilnHealth]:
    rows = store.all(
        "SELECT id FROM resources WHERE kind = 'kiln' AND status = 'in_service' ORDER BY id"
    )
    return [kiln_health(store, int(row["id"])) for row in rows]
