"""Weekly rota templates: a standing pattern materialised into shifts.

A template says "Tess, technician, Tuesdays 09:00-13:00 UTC".
Materialising a week creates the concrete shifts, skipping (and
reporting) any that clash with shifts already scheduled by hand,
so re-running a week is safe.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

STATUSES = ("active", "inactive")


@dataclass(frozen=True)
class RotaTemplate:
    id: int
    staff_id: int
    weekday: int
    start_minute: int
    end_minute: int
    role: str
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "staff_id": self.staff_id,
            "weekday": self.weekday,
            "start_minute": self.start_minute,
            "end_minute": self.end_minute,
            "role": self.role,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> RotaTemplate:
    return RotaTemplate(
        id=int(row["id"]),
        staff_id=int(row["staff_id"]),
        weekday=int(row["weekday"]),
        start_minute=int(row["start_minute"]),
        end_minute=int(row["end_minute"]),
        role=str(row["role"]),
        status=str(row["status"]),
    )


def get_template(store: Store, template_id: int) -> RotaTemplate:
    return _from_row(get_or_404(store, "rota template", template_id))
