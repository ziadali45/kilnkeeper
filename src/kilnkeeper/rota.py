"""Weekly rota templates: a standing pattern materialised into shifts.

A template says "Tess, technician, Tuesdays 09:00-13:00 UTC".
Materialising a week creates the concrete shifts, skipping (and
reporting) any that clash with shifts already scheduled by hand,
so re-running a week is safe.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.query import get_or_404
from kilnkeeper.staff import ROLES, get_staff
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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


def list_templates(
    store: Store, *, staff_id: int | None = None, status: str | None = None
) -> list[RotaTemplate]:
    from kilnkeeper.query import ClauseBuilder

    builder = ClauseBuilder().choice("status", status, STATUSES).eq("staff_id", staff_id)
    rows = store.all(
        f"SELECT * FROM rota_templates{builder.where()} ORDER BY staff_id, weekday, start_minute",
        builder.params,
    )
    return [_from_row(row) for row in rows]


def add_template(
    store: Store,
    *,
    staff_id: int,
    weekday: int,
    start_minute: int,
    end_minute: int,
    actor: str,
    role: str | None = None,
) -> RotaTemplate:
    actor = require_actor(actor)
    if not 0 <= weekday <= 6:
        raise ValidationError("weekday must be 0 (Monday) to 6 (Sunday)")
    if not 0 <= start_minute < end_minute <= 1440:
        raise ValidationError("template window must be within one day, start before end")
    with store.transaction():
        member = get_staff(store, staff_id)
        template_role = role or member.role
        if template_role not in ROLES:
            raise ValidationError(f"role must be one of {ROLES}, got {template_role!r}")
        clash = store.one(
            "SELECT id FROM rota_templates WHERE staff_id = ? AND weekday = ?"
            " AND status = 'active' AND start_minute < ? AND ? < end_minute",
            (staff_id, weekday, end_minute, start_minute),
        )
        if clash is not None:
            raise ConflictError(
                f"rota template {int(clash['id'])} already covers that weekday window",
                details={"template_id": int(clash["id"])},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO rota_templates (staff_id, weekday, start_minute, end_minute,"
            " role, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (staff_id, weekday, start_minute, end_minute, template_role, actor, stamp, stamp),
        )
        template_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="rota_template.added",
            entity="rota_template",
            entity_id=template_id,
            detail={"staff_id": staff_id, "weekday": weekday},
        )
        return get_template(store, template_id)


def set_template_status(store: Store, template_id: int, status: str, *, actor: str) -> RotaTemplate:
    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        get_template(store, template_id)
        store.execute(
            "UPDATE rota_templates SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), template_id),
        )
        store.audit(
            actor=actor,
            action=f"rota_template.{status}",
            entity="rota_template",
            entity_id=template_id,
            detail={},
        )
        return get_template(store, template_id)
