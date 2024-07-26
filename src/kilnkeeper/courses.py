"""Course templates: the reusable shape of a class.

A course is a template ("Intro to Wheel, 6 weeks"). Scheduling an
offering snapshots these terms, so editing or retiring a template never
rewrites a cohort that was already sold.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ValidationError, require_actor
from kilnkeeper.materials import get_material
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

LEVELS = ("", "intro", "intermediate", "advanced", "all_levels")
STATUSES = ("active", "retired")


@dataclass(frozen=True)
class Course:
    id: int
    title: str
    level: str
    description: str
    session_count: int
    session_minutes: int
    capacity: int
    fee_cents: int
    clay_grams_included: int
    clay_material_id: int | None
    firing_units_included: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "level": self.level,
            "description": self.description,
            "session_count": self.session_count,
            "session_minutes": self.session_minutes,
            "capacity": self.capacity,
            "fee_cents": self.fee_cents,
            "fee": format_cents(self.fee_cents),
            "clay_grams_included": self.clay_grams_included,
            "clay_material_id": self.clay_material_id,
            "firing_units_included": self.firing_units_included,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> Course:
    return Course(
        id=int(row["id"]),
        title=str(row["title"]),
        level=str(row["level"]),
        description=str(row["description"]),
        session_count=int(row["session_count"]),
        session_minutes=int(row["session_minutes"]),
        capacity=int(row["capacity"]),
        fee_cents=int(row["fee_cents"]),
        clay_grams_included=int(row["clay_grams_included"]),
        clay_material_id=row["clay_material_id"],
        firing_units_included=int(row["firing_units_included"]),
        status=str(row["status"]),
    )


def get_course(store: Store, course_id: int) -> Course:
    return _from_row(get_or_404(store, "course", course_id))


def _validate_terms(
    *,
    title: str,
    level: str,
    session_count: int,
    session_minutes: int,
    capacity: int,
    fee_cents: int,
    clay_grams_included: int,
    clay_material_id: int | None,
    firing_units_included: int,
) -> str:
    cleaned = " ".join(title.split())
    if not cleaned:
        raise ValidationError("course title must not be blank")
    if level not in LEVELS:
        raise ValidationError(f"level must be one of {LEVELS}, got {level!r}")
    if session_count < 1:
        raise ValidationError("session_count must be at least 1")
    if session_minutes < 15:
        raise ValidationError("session_minutes must be at least 15")
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    if fee_cents < 0:
        raise ValidationError("fee must not be negative")
    if clay_grams_included < 0 or firing_units_included < 0:
        raise ValidationError("included clay/firing amounts must not be negative")
    if clay_grams_included > 0 and clay_material_id is None:
        raise ValidationError("included clay needs a clay material to draw from")
    return cleaned


def create_course(
    store: Store,
    *,
    title: str,
    actor: str,
    level: str = "",
    description: str = "",
    session_count: int = 1,
    session_minutes: int = 120,
    capacity: int = 1,
    fee_cents: int = 0,
    clay_grams_included: int = 0,
    clay_material_id: int | None = None,
    firing_units_included: int = 0,
) -> Course:
    actor = require_actor(actor)
    cleaned = _validate_terms(
        title=title,
        level=level,
        session_count=session_count,
        session_minutes=session_minutes,
        capacity=capacity,
        fee_cents=fee_cents,
        clay_grams_included=clay_grams_included,
        clay_material_id=clay_material_id,
        firing_units_included=firing_units_included,
    )
    stamp = format_instant(now_utc())
    with store.transaction():
        if clay_material_id is not None:
            get_material(store, clay_material_id)
        cursor = store.execute(
            "INSERT INTO courses (title, level, description, session_count,"
            " session_minutes, capacity, fee_cents, clay_grams_included,"
            " clay_material_id, firing_units_included, status, created_by,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                cleaned,
                level,
                description.strip(),
                session_count,
                session_minutes,
                capacity,
                fee_cents,
                clay_grams_included,
                clay_material_id,
                firing_units_included,
                actor,
                stamp,
                stamp,
            ),
        )
        course_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="course.created",
            entity="course",
            entity_id=course_id,
            detail={"title": cleaned, "fee_cents": fee_cents},
        )
        return get_course(store, course_id)


def list_courses(
    store: Store,
    *,
    status: str | None = None,
    level: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Course]:
    builder = ClauseBuilder().choice("status", status, STATUSES).choice("level", level, LEVELS)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM courses{builder.where()} ORDER BY title COLLATE NOCASE, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
