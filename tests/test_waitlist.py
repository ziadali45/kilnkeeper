from datetime import datetime, timezone

import pytest

from kilnkeeper.bookings import create_booking
from kilnkeeper.errors import ConflictError, NotFoundError
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.resources import add_maintenance, create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant
from kilnkeeper.waitlist import get_entry, join_waitlist, queue_position

ACTOR = "front-desk"
UTC = timezone.utc
NOW = datetime(2026, 3, 1, 9, tzinfo=UTC)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    ids = {}
    for name in ("ada", "grace", "hopper"):
        member = create_member(
            memory_store, name=name.title(), email=f"{name}@example.org", actor=ACTOR
        )
        ids[name] = member.id
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 1", actor=ACTOR, hourly_rate_cents=600
    )
    shelf = create_resource(memory_store, kind="shelf", name="Shelf A", actor=ACTOR, capacity=4)
    ids["wheel"] = wheel.id
    ids["shelf"] = shelf.id
    return ids


def book_wheel(store: Store, ids: dict[str, int], member: str = "ada") -> int:
    booking = create_booking(
        store,
        member_id=ids[member],
        resource_id=ids["wheel"],
        window=Window(at(2, 10), at(2, 12)),
        actor=ACTOR,
        now=NOW,
    )
    return booking.id


def insert_entry(store: Store, ids: dict[str, int], member: str, *, created: datetime = NOW) -> int:
    stamp = format_instant(created)
    cursor = store.execute(
        "INSERT INTO waitlist_entries (member_id, resource_id, starts_at, ends_at,"
        " quantity, status, expires_at, created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 1, 'waiting', ?, ?, ?, ?)",
        (
            ids[member],
            ids["wheel"],
            format_instant(at(2, 10)),
            format_instant(at(2, 12)),
            format_instant(at(2, 10)),
            ACTOR,
            stamp,
            stamp,
        ),
    )
    return int(cursor.lastrowid or 0)


def test_entry_mapping_and_lookup(memory_store: Store, studio: dict[str, int]) -> None:
    with memory_store.transaction():
        entry_id = insert_entry(memory_store, studio, "grace")
    entry = get_entry(memory_store, entry_id)
    assert entry.status == "waiting"
    assert entry.window == Window(at(2, 10), at(2, 12))
    assert entry.to_dict()["member_id"] == studio["grace"]
    with pytest.raises(NotFoundError):
        get_entry(memory_store, 9999)


def test_queue_position_counts_earlier_overlapping(
    memory_store: Store, studio: dict[str, int]
) -> None:
    with memory_store.transaction():
        first = insert_entry(memory_store, studio, "grace")
        second = insert_entry(memory_store, studio, "hopper")
    assert queue_position(memory_store, get_entry(memory_store, first)) == 1
    assert queue_position(memory_store, get_entry(memory_store, second)) == 2


def join(store: Store, ids: dict[str, int], member: str = "grace") -> object:
    return join_waitlist(
        store,
        member_id=ids[member],
        resource_id=ids["wheel"],
        window=Window(at(2, 10), at(2, 12)),
        actor=ACTOR,
        now=NOW,
    )


def test_join_when_available_is_refused(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(ConflictError, match="book directly"):
        join(memory_store, studio)


def test_join_when_full_and_duplicate_refused(memory_store: Store, studio: dict[str, int]) -> None:
    book_wheel(memory_store, studio)
    entry = join(memory_store, studio)
    assert entry.status == "waiting"  # type: ignore[attr-defined]
    with pytest.raises(ConflictError) as caught:
        join(memory_store, studio)
    assert caught.value.details["entry_id"] == entry.id  # type: ignore[attr-defined]


def test_join_when_maintenance_blocked(memory_store: Store, studio: dict[str, int]) -> None:
    add_maintenance(
        memory_store, studio["wheel"], Window(at(2, 0), at(3, 0)), reason="motor", actor=ACTOR
    )
    entry = join(memory_store, studio)
    assert entry.status == "waiting"  # type: ignore[attr-defined]


def test_join_refuses_unfixable_rules(memory_store: Store, studio: dict[str, int]) -> None:
    book_wheel(memory_store, studio)
    set_member_status(memory_store, studio["grace"], "paused", actor=ACTOR)
    with pytest.raises(ConflictError, match="not active"):
        join(memory_store, studio)
