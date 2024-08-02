"""Bookings, waitlist holds and class sessions share one capacity peak."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.booking_rules import capacity_peak, resource_commitments
from kilnkeeper.bookings import create_booking
from kilnkeeper.errors import ConflictError
from kilnkeeper.members import create_member
from kilnkeeper.resources import create_resource, get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant

ACTOR = "desk"
START = datetime(2027, 1, 5, 18, 0, tzinfo=UTC)


def _seed_session(store: Store, resource_id: int, window: Window) -> int:
    """Insert a scheduled session allocation directly (scheduling lands later)."""
    stamp = format_instant(START - timedelta(days=1))
    store.execute(
        "INSERT INTO instructors (id, name, email, created_at, updated_at)"
        " VALUES (1, 'Ada', 'ada@example.org', ?, ?)",
        (stamp, stamp),
    )
    store.execute(
        "INSERT INTO courses (id, title, session_count, session_minutes, capacity,"
        " created_by, created_at, updated_at) VALUES (1, 'Intro', 1, 120, 8, 'desk', ?, ?)",
        (stamp, stamp),
    )
    store.execute(
        "INSERT INTO class_offerings (id, course_id, instructor_id, room_resource_id,"
        " title, session_minutes, capacity, created_by, created_at, updated_at)"
        " VALUES (1, 1, 1, ?, 'Intro', 120, 8, 'desk', ?, ?)",
        (resource_id, stamp, stamp),
    )
    cursor = store.execute(
        "INSERT INTO class_sessions (offering_id, sequence, starts_at, ends_at,"
        " created_at, updated_at) VALUES (1, 1, ?, ?, ?, ?)",
        (format_instant(window.start), format_instant(window.end), stamp, stamp),
    )
    session_id = int(cursor.lastrowid or 0)
    store.execute(
        "INSERT INTO class_session_resources (session_id, resource_id, quantity) VALUES (?, ?, 1)",
        (session_id, resource_id),
    )
    return session_id


def test_session_allocation_counts_in_peak_and_blocks_booking(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    window = Window(START, START + timedelta(hours=2))
    session_id = _seed_session(memory_store, wheel.id, window)
    spans = resource_commitments(memory_store, get_resource(memory_store, wheel.id), window)
    assert [(span.origin, span.quantity) for span in spans] == [("class_session", 1)]
    assert capacity_peak(memory_store, get_resource(memory_store, wheel.id), window) == 1
    assert (
        capacity_peak(
            memory_store,
            get_resource(memory_store, wheel.id),
            window,
            exclude_session_id=session_id,
        )
        == 0
    )
    with pytest.raises(ConflictError):
        create_booking(
            memory_store,
            member_id=member.id,
            resource_id=wheel.id,
            window=window,
            actor=ACTOR,
            now=START - timedelta(days=1),
        )


def test_cancelled_session_holds_no_capacity(memory_store: Store) -> None:
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    window = Window(START, START + timedelta(hours=2))
    session_id = _seed_session(memory_store, wheel.id, window)
    memory_store.execute(
        "UPDATE class_sessions SET status = 'cancelled' WHERE id = ?", (session_id,)
    )
    assert capacity_peak(memory_store, get_resource(memory_store, wheel.id), window) == 0
