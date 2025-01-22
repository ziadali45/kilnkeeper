"""Scheduled class cohorts: offerings and their sessions.

Scheduling snapshots the course terms into the offering and materialises
one session row per meeting. Resource allocation checks live in
:mod:`kilnkeeper.allocation`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.allocation import check_instructor_free, resolve_allocations
from kilnkeeper.courses import get_course
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.instructors import get_instructor
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.recurrence import expand_series, validate_typed_anchor
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant
from kilnkeeper.waitlist import expire_waitlist

STATUSES = ("scheduled", "running", "completed", "cancelled")
SESSION_STATUSES = ("scheduled", "completed", "cancelled")


@dataclass(frozen=True)
class Offering:
    id: int
    course_id: int
    instructor_id: int
    room_resource_id: int
    title: str
    session_minutes: int
    capacity: int
    fee_cents: int
    clay_grams_included: int
    clay_material_id: int | None
    firing_units_included: int
    instructor_pay_cents_per_session: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "course_id": self.course_id,
            "instructor_id": self.instructor_id,
            "room_resource_id": self.room_resource_id,
            "title": self.title,
            "session_minutes": self.session_minutes,
            "capacity": self.capacity,
            "fee_cents": self.fee_cents,
            "fee": format_cents(self.fee_cents),
            "clay_grams_included": self.clay_grams_included,
            "clay_material_id": self.clay_material_id,
            "firing_units_included": self.firing_units_included,
            "instructor_pay_cents_per_session": self.instructor_pay_cents_per_session,
            "status": self.status,
        }


@dataclass(frozen=True)
class ClassSession:
    id: int
    offering_id: int
    sequence: int
    window: Window
    status: str
    cancel_reason: str
    is_makeup: bool
    resource_ids: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "offering_id": self.offering_id,
            "sequence": self.sequence,
            "window": self.window.to_dict(),
            "status": self.status,
            "cancel_reason": self.cancel_reason,
            "is_makeup": self.is_makeup,
            "resource_ids": list(self.resource_ids),
        }


def _offering_from_row(row: sqlite3.Row) -> Offering:
    return Offering(
        id=int(row["id"]),
        course_id=int(row["course_id"]),
        instructor_id=int(row["instructor_id"]),
        room_resource_id=int(row["room_resource_id"]),
        title=str(row["title"]),
        session_minutes=int(row["session_minutes"]),
        capacity=int(row["capacity"]),
        fee_cents=int(row["fee_cents"]),
        clay_grams_included=int(row["clay_grams_included"]),
        clay_material_id=row["clay_material_id"],
        firing_units_included=int(row["firing_units_included"]),
        instructor_pay_cents_per_session=int(row["instructor_pay_cents_per_session"]),
        status=str(row["status"]),
    )


def get_offering(store: Store, offering_id: int) -> Offering:
    return _offering_from_row(get_or_404(store, "class offering", offering_id))


def _session_from_row(store: Store, row: sqlite3.Row) -> ClassSession:
    allocations = store.all(
        "SELECT resource_id FROM class_session_resources WHERE session_id = ? ORDER BY resource_id",
        (int(row["id"]),),
    )
    return ClassSession(
        id=int(row["id"]),
        offering_id=int(row["offering_id"]),
        sequence=int(row["sequence"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        status=str(row["status"]),
        cancel_reason=str(row["cancel_reason"]),
        is_makeup=bool(row["is_makeup"]),
        resource_ids=tuple(int(item["resource_id"]) for item in allocations),
    )


def get_session(store: Store, session_id: int) -> ClassSession:
    return _session_from_row(store, get_or_404(store, "class session", session_id))


def list_sessions(store: Store, offering_id: int) -> list[ClassSession]:
    get_offering(store, offering_id)
    rows = store.all(
        "SELECT * FROM class_sessions WHERE offering_id = ? ORDER BY sequence",
        (offering_id,),
    )
    return [_session_from_row(store, row) for row in rows]


def list_offerings(
    store: Store,
    *,
    status: str | None = None,
    instructor_id: int | None = None,
    course_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Offering]:
    builder = (
        ClauseBuilder()
        .choice("status", status, STATUSES)
        .eq("instructor_id", instructor_id)
        .eq("course_id", course_id)
    )
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM class_offerings{builder.where()} ORDER BY id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_offering_from_row(row) for row in rows]


def schedule_offering(
    store: Store,
    *,
    course_id: int,
    instructor_id: int,
    room_resource_id: int,
    windows: list[Window],
    actor: str,
    wheel_count: int | None = None,
    resource_ids: list[int] | None = None,
    instructor_pay_cents_per_session: int | None = None,
    now: datetime | None = None,
) -> Offering:
    """Schedule a cohort with explicit session windows, terms snapshotted."""
    actor = require_actor(actor)
    moment = now or now_utc()
    if not windows:
        raise ValidationError("an offering needs at least one session window")
    if instructor_pay_cents_per_session is not None and instructor_pay_cents_per_session < 0:
        raise ValidationError("instructor pay per session must not be negative")
    ordered = sorted(windows, key=lambda item: item.start)
    with store.transaction():
        course = get_course(store, course_id)
        if course.status != "active":
            raise ConflictError(f"course {course_id} is retired and cannot be scheduled")
        instructor = get_instructor(store, instructor_id)
        if instructor.status != "active":
            raise ConflictError(f"instructor {instructor_id} is inactive")
        for window in ordered:
            if window.start < moment:
                raise ValidationError("a class session cannot start in the past")
            if window.minutes != course.session_minutes:
                raise ValidationError(
                    f"session windows must last {course.session_minutes} minutes"
                    f" (the course session length), got {window.minutes}"
                )
        check_instructor_free(store, instructor_id, ordered)
        expire_waitlist(store, actor=actor, now=moment)
        allocated = resolve_allocations(
            store,
            room_resource_id=room_resource_id,
            windows=ordered,
            wheel_count=wheel_count,
            resource_ids=resource_ids,
        )
        pay = instructor_pay_cents_per_session
        if pay is None:
            pay = (instructor.hourly_pay_cents * course.session_minutes + 30) // 60
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO class_offerings (course_id, instructor_id, room_resource_id,"
            " title, session_minutes, capacity, fee_cents, clay_grams_included,"
            " clay_material_id, firing_units_included,"
            " instructor_pay_cents_per_session, status, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?)",
            (
                course.id,
                instructor.id,
                room_resource_id,
                course.title,
                course.session_minutes,
                course.capacity,
                course.fee_cents,
                course.clay_grams_included,
                course.clay_material_id,
                course.firing_units_included,
                pay,
                actor,
                stamp,
                stamp,
            ),
        )
        offering_id = int(cursor.lastrowid or 0)
        for sequence, window in enumerate(ordered, start=1):
            session_cursor = store.execute(
                "INSERT INTO class_sessions (offering_id, sequence, starts_at, ends_at,"
                " status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'scheduled', ?, ?)",
                (
                    offering_id,
                    sequence,
                    format_instant(window.start),
                    format_instant(window.end),
                    stamp,
                    stamp,
                ),
            )
            session_id = int(session_cursor.lastrowid or 0)
            for resource in allocated:
                store.execute(
                    "INSERT INTO class_session_resources (session_id, resource_id, quantity)"
                    " VALUES (?, ?, 1)",
                    (session_id, resource.id),
                )
        store.audit(
            actor=actor,
            action="class.offering_scheduled",
            entity="class_offering",
            entity_id=offering_id,
            detail={
                "course_id": course.id,
                "instructor_id": instructor.id,
                "sessions": len(ordered),
                "resource_ids": [resource.id for resource in allocated],
            },
        )
        return get_offering(store, offering_id)


def schedule_weekly_offering(
    store: Store,
    *,
    course_id: int,
    instructor_id: int,
    room_resource_id: int,
    first_start: datetime,
    timezone_name: str,
    actor: str,
    wheel_count: int | None = None,
    resource_ids: list[int] | None = None,
    instructor_pay_cents_per_session: int | None = None,
    now: datetime | None = None,
) -> Offering:
    """Weekly cohort: same local time each week, DST rules shared with series."""
    validate_typed_anchor(first_start, timezone_name)
    course = get_course(store, course_id)
    occurrences = expand_series(
        first_start,
        timezone_name=timezone_name,
        interval_weeks=1,
        count=course.session_count,
        duration_minutes=course.session_minutes,
    )
    return schedule_offering(
        store,
        course_id=course_id,
        instructor_id=instructor_id,
        room_resource_id=room_resource_id,
        windows=[occurrence.window for occurrence in occurrences],
        actor=actor,
        wheel_count=wheel_count,
        resource_ids=resource_ids,
        instructor_pay_cents_per_session=instructor_pay_cents_per_session,
        now=now,
    )
