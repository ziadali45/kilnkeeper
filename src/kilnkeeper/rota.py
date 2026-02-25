"""Weekly rota templates: a standing pattern materialised into shifts.

A template says "Tess, technician, Tuesdays 09:00-13:00 UTC".
Materialising a week creates the concrete shifts, skipping (and
reporting) any that clash with shifts already scheduled by hand,
so re-running a week is safe.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.shifts import Shift, schedule_shift
from kilnkeeper.staff import ROLES, get_staff
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc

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
        return asdict(self)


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
    store: Store,
    *,
    staff_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[RotaTemplate]:
    builder = ClauseBuilder().choice("status", status, STATUSES).eq("staff_id", staff_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM rota_templates{builder.where()}"
        f" ORDER BY staff_id, weekday, start_minute{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def _check_template_clash(
    store: Store,
    *,
    staff_id: int,
    weekday: int,
    start_minute: int,
    end_minute: int,
    exclude_id: int = 0,
) -> None:
    clash = store.one(
        "SELECT id FROM rota_templates WHERE staff_id = ? AND weekday = ?"
        " AND status = 'active' AND id != ? AND start_minute < ? AND ? < end_minute",
        (staff_id, weekday, exclude_id, end_minute, start_minute),
    )
    if clash is not None:
        raise ConflictError(
            f"rota template {int(clash['id'])} already covers that weekday window",
            details={"template_id": int(clash["id"])},
        )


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
        if member.status != "active":
            raise ConflictError(f"staff {staff_id} is {member.status}")
        template_role = role or member.role
        if template_role != member.role and member.role != "manager":
            raise ConflictError(
                f"staff {staff_id} is {member.role}; template role {template_role} "
                "needs that qualification"
            )
        if template_role not in ROLES:
            raise ValidationError(f"role must be one of {ROLES}, got {template_role!r}")
        _check_template_clash(
            store,
            staff_id=staff_id,
            weekday=weekday,
            start_minute=start_minute,
            end_minute=end_minute,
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
        template = get_template(store, template_id)
        if status == "active":
            owner = get_staff(store, template.staff_id)
            if owner.status != "active":
                raise ConflictError(f"staff {owner.id} is {owner.status}")
        if status == "active" and template.status != "active":
            # Reactivation re-enters the same overlap rule as adding:
            # another template may have taken the window meanwhile.
            _check_template_clash(
                store,
                staff_id=template.staff_id,
                weekday=template.weekday,
                start_minute=template.start_minute,
                end_minute=template.end_minute,
                exclude_id=template_id,
            )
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


def materialise_week(
    store: Store, *, week_start: date, actor: str, staff_id: int | None = None
) -> dict[str, object]:
    """Create shifts for one Monday-start week from active templates.

    Clashes with hand-scheduled shifts are skipped and reported, so
    re-running the same week creates nothing new.
    """
    actor = require_actor(actor)
    if week_start.weekday() != 0:
        raise ValidationError("week_start must be a Monday")
    if staff_id is not None:
        get_staff(store, staff_id)
    created: list[Shift] = []
    skipped: list[dict[str, object]] = []
    with store.transaction():
        for template in list_templates(store, staff_id=staff_id, status="active"):
            day = week_start + timedelta(days=template.weekday)
            start = datetime.combine(day, time.min, tzinfo=timezone.utc) + timedelta(
                minutes=template.start_minute
            )
            end = datetime.combine(day, time.min, tzinfo=timezone.utc) + timedelta(
                minutes=template.end_minute
            )
            try:
                shift = schedule_shift(
                    store,
                    staff_id=template.staff_id,
                    window=Window(start, end),
                    actor=actor,
                    role=template.role,
                    notes=f"rota template {template.id}",
                )
            except ConflictError as exc:
                skipped.append(
                    {"template_id": template.id, "date": day.isoformat(), "reason": str(exc)}
                )
            else:
                created.append(shift)
        store.audit(
            actor=actor,
            action="rota.materialised",
            entity="rota_template",
            entity_id=0,
            detail={
                "week_start": week_start.isoformat(),
                "created": len(created),
                "skipped": len(skipped),
            },
        )
    return {
        "week_start": week_start.isoformat(),
        "created": [shift.to_dict() for shift in created],
        "created_count": len(created),
        "skipped": skipped,
    }


def materialise_weeks(
    store: Store,
    *,
    week_start: date,
    weeks: int,
    actor: str,
    staff_id: int | None = None,
) -> dict[str, object]:
    """Materialise several consecutive rota weeks in one run."""
    actor = require_actor(actor)
    if not 1 <= weeks <= 52:
        raise ValidationError("weeks must be between 1 and 52")
    if week_start.weekday() != 0:
        raise ValidationError("week_start must be a Monday")
    try:
        week_start + timedelta(weeks=weeks)
    except OverflowError as exc:
        raise ValidationError("rota weeks run past the calendar") from exc
    if staff_id is not None:
        get_staff(store, staff_id)
    runs = [
        materialise_week(
            store,
            week_start=week_start + timedelta(weeks=offset),
            actor=actor,
            staff_id=staff_id,
        )
        for offset in range(weeks)
    ]
    return {
        "week_start": week_start.isoformat(),
        "weeks": weeks,
        "created_count": sum(int(str(run["created_count"])) for run in runs),
        "skipped_count": sum(
            len(run["skipped"]) if isinstance(run["skipped"], list) else 0 for run in runs
        ),
        "runs": runs,
    }
