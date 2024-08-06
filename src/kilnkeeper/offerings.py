"""Scheduled class cohorts: offerings, sessions, resource allocation.

Scheduling snapshots the course terms into the offering and materialises
one session row per meeting. Each session explicitly allocates the room
plus specific wheels/tables; those allocations are capacity commitments
in the same peak logic as bookings and waitlist holds (see
:mod:`kilnkeeper.booking_rules`), so a wheel held by the Tuesday class
cannot be booked, and a session cannot be scheduled over a booking.
Kilns and shelves are never allocated to a session.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, parse_instant

STATUSES = ("scheduled", "running", "completed", "cancelled")
SESSION_STATUSES = ("scheduled", "completed", "cancelled")
ALLOCATABLE_KINDS = ("room", "wheel", "table")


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
