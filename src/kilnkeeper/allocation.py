"""Class session resource allocation checks.

A session explicitly allocates the room plus specific wheels/tables;
those allocations are capacity commitments in the same peak logic as
bookings and waitlist holds (see :mod:`kilnkeeper.booking_rules`), so a
wheel held by the Tuesday class cannot be booked, and a session cannot
be scheduled over a booking. Kilns and shelves are never allocated.
"""

from __future__ import annotations

from itertools import pairwise

from kilnkeeper.booking_rules import capacity_peak, maintenance_blockers
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.resources import Resource, get_resource, list_resources
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant

ALLOCATABLE_KINDS = ("room", "wheel", "table")


def check_allocation(
    store: Store,
    resource: Resource,
    window: Window,
    *,
    exclude_session_id: int | None = None,
) -> None:
    """One allocated resource must be free, in service and unmaintained."""
    if resource.kind not in ALLOCATABLE_KINDS:
        raise ValidationError(
            f"a class session cannot allocate a {resource.kind};"
            " classes hold rooms, wheels and tables",
            details={"resource_id": resource.id, "kind": resource.kind},
        )
    if not resource.is_bookable:
        raise ConflictError(f"resource {resource.id} is {resource.status}")
    blocked = maintenance_blockers(store, resource, window)
    if blocked:
        raise ConflictError(
            "resource is under maintenance in that window",
            details={"resource_id": resource.id, "maintenance_id": blocked[0].id},
        )
    peak = capacity_peak(store, resource, window, exclude_session_id=exclude_session_id)
    if peak + 1 > resource.capacity:
        raise ConflictError(
            f"{resource.kind} {resource.name} is already committed in that window",
            details={"resource_id": resource.id, "capacity": resource.capacity, "peak": peak},
        )


def check_instructor_free(
    store: Store,
    instructor_id: int,
    windows: list[Window],
    *,
    exclude_offering_id: int | None = None,
) -> None:
    """An instructor cannot teach two overlapping scheduled sessions."""
    for window in windows:
        row = store.one(
            "SELECT s.id AS session_id FROM class_sessions s"
            " JOIN class_offerings o ON o.id = s.offering_id"
            " WHERE o.instructor_id = ? AND s.status = 'scheduled'"
            " AND o.id IS NOT ? AND s.starts_at < ? AND ? < s.ends_at"
            " ORDER BY s.starts_at, s.id LIMIT 1",
            (
                instructor_id,
                exclude_offering_id,
                format_instant(window.end),
                format_instant(window.start),
            ),
        )
        if row is not None:
            raise ConflictError(
                "instructor already teaches a session in that window",
                details={"instructor_id": instructor_id, "session_id": int(row["session_id"])},
            )
    ordered = sorted(windows, key=lambda item: item.start)
    for earlier, later in pairwise(ordered):
        if earlier.overlaps(later):
            raise ValidationError("sessions of one offering must not overlap each other")


def first_fit_wheels(store: Store, windows: list[Window], count: int) -> list[Resource]:
    """First ``count`` wheels (by name) free for every session window."""
    if count < 0:
        raise ValidationError("wheel count must not be negative")
    chosen: list[Resource] = []
    for wheel in list_resources(store, kind="wheel", status="in_service", limit=1000):
        if len(chosen) == count:
            break
        try:
            for window in windows:
                check_allocation(store, wheel, window)
        except ConflictError:
            continue
        chosen.append(wheel)
    if len(chosen) < count:
        raise ConflictError(
            f"only {len(chosen)} wheels are free for every session, {count} requested",
            details={"requested": count, "available": len(chosen)},
        )
    return chosen


def resolve_allocations(
    store: Store,
    *,
    room_resource_id: int,
    windows: list[Window],
    wheel_count: int | None = None,
    resource_ids: list[int] | None = None,
) -> list[Resource]:
    """Room plus explicit resources, or room plus first-fit wheels."""
    if wheel_count is not None and resource_ids:
        raise ValidationError("pass either a wheel count or explicit resources, not both")
    room = get_resource(store, room_resource_id)
    if room.kind != "room":
        raise ValidationError(
            f"the class room must be a room resource, got {room.kind}",
            details={"resource_id": room.id, "kind": room.kind},
        )
    allocated = [room]
    if resource_ids:
        seen = {room.id}
        for resource_id in resource_ids:
            if resource_id in seen:
                raise ValidationError(f"resource {resource_id} allocated twice")
            seen.add(resource_id)
            allocated.append(get_resource(store, resource_id))
    elif wheel_count:
        allocated.extend(first_fit_wheels(store, windows, wheel_count))
    for resource in allocated:
        for window in windows:
            check_allocation(store, resource, window)
    return allocated
