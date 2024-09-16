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

from kilnkeeper.store import Store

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
    baseline_firings: int = 0,
) -> MaintenanceProfile:
    """Create or update a kiln's profile. The baseline watermark is
    set at creation to the newest load, so firings before tracking
    began never count; ``baseline_firings`` records wear the elements
    already had. Updating interval/warn keeps the watermark."""
    from kilnkeeper.errors import ValidationError, require_actor
    from kilnkeeper.resources import get_resource
    from kilnkeeper.timewin import format_instant, now_utc

    actor = require_actor(actor)
    if element_interval_firings <= 0:
        raise ValidationError("element interval must be greater than zero")
    if not 1 <= warn_percent <= 100:
        raise ValidationError("warn percent must be between 1 and 100")
    if baseline_firings < 0:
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
                    baseline_firings,
                    actor,
                    stamp,
                    stamp,
                ),
            )
        else:
            store.execute(
                "UPDATE kiln_maintenance_profiles SET element_interval_firings = ?,"
                " warn_percent = ?, updated_at = ? WHERE kiln_resource_id = ?",
                (element_interval_firings, warn_percent, stamp, kiln_resource_id),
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
