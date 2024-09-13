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
