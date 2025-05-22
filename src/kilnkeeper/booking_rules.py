"""Shared booking rules: validation, capacity spans and conflict checks.

Bookings and waitlist entries must obey exactly the same rules, so the
rule set lives here once. Capacity is expressed as spans — a window plus
a quantity — so confirmed bookings and offered waitlist holds feed the
same peak-usage calculation.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import Member, get_member
from kilnkeeper.resources import MaintenanceWindow, Resource, get_resource, maintenance_overlapping
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

HANDS_ON_KINDS = ("wheel", "table", "room")
MAX_MINUTES = {
    "wheel": 4 * 60,
    "table": 8 * 60,
    "room": 12 * 60,
    "kiln": 72 * 60,
    "shelf": 90 * 24 * 60,
}
MIN_MINUTES = 15


@dataclass(frozen=True)
class Span:
    """A quantity of a resource held over a window."""

    window: Window
    quantity: int
    origin: str = ""


def price_for_minutes(hourly_rate_cents: int, minutes: int, quantity: int) -> int:
    """Hourly rate prorated per minute per unit, rounded half-up."""
    numerator = hourly_rate_cents * minutes * quantity
    return (numerator + 30) // 60


def price_for(resource: Resource, window: Window, quantity: int) -> int:
    return price_for_minutes(resource.hourly_rate_cents, window.minutes, quantity)


def _overlap_bounds(resource: Resource, window: Window) -> tuple[str, str]:
    buffered = resource.buffered(window)
    reach = timedelta(minutes=resource.setup_minutes + resource.cleanup_minutes)
    return format_instant(buffered.end + reach), format_instant(buffered.start - reach)


def _spans(
    rows: list[sqlite3.Row], resource: Resource, window: Window, origin: str = ""
) -> list[Span]:
    buffered = resource.buffered(window)
    spans = []
    for row in rows:
        span = Span(
            Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
            int(row["quantity"]),
            origin,
        )
        if resource.buffered(span.window).overlaps(buffered):
            spans.append(span)
    return spans


def confirmed_spans(store: Store, resource: Resource, window: Window) -> list[Span]:
    """Confirmed bookings whose buffered windows overlap ``window``."""
    end_bound, start_bound = _overlap_bounds(resource, window)
    rows = store.all(
        "SELECT starts_at, ends_at, quantity FROM bookings"
        " WHERE resource_id = ? AND status = 'confirmed'"
        " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
        (resource.id, end_bound, start_bound),
    )
    return _spans(list(rows), resource, window, "booking")


def offered_hold_spans(
    store: Store,
    resource: Resource,
    window: Window,
    *,
    exclude_entry_id: int | None = None,
) -> list[Span]:
    """Offered waitlist holds count against capacity like bookings."""
    end_bound, start_bound = _overlap_bounds(resource, window)
    rows = store.all(
        "SELECT starts_at, ends_at, quantity FROM waitlist_entries"
        " WHERE resource_id = ? AND status = 'offered'"
        " AND starts_at < ? AND ? < ends_at AND id IS NOT ?"
        " ORDER BY starts_at, id",
        (resource.id, end_bound, start_bound, exclude_entry_id),
    )
    return _spans(list(rows), resource, window, "waitlist_hold")


def session_spans(
    store: Store,
    resource: Resource,
    window: Window,
    *,
    exclude_session_id: int | None = None,
) -> list[Span]:
    """Scheduled class-session allocations count against capacity."""
    end_bound, start_bound = _overlap_bounds(resource, window)
    rows = store.all(
        "SELECT s.starts_at AS starts_at, s.ends_at AS ends_at, a.quantity AS quantity"
        " FROM class_session_resources a"
        " JOIN class_sessions s ON s.id = a.session_id"
        " WHERE a.resource_id = ? AND s.status = 'scheduled'"
        " AND s.starts_at < ? AND ? < s.ends_at AND s.id IS NOT ?"
        " ORDER BY s.starts_at, s.id",
        (resource.id, end_bound, start_bound, exclude_session_id),
    )
    return _spans(list(rows), resource, window, "class_session")


def peak_usage(spans: list[Span], resource: Resource, window: Window) -> int:
    """Maximum concurrent quantity inside ``window`` (buffers included)."""
    buffered = resource.buffered(window)
    events: list[tuple[datetime, int]] = []
    for span in spans:
        clipped = resource.buffered(span.window).intersection(buffered)
        if clipped is None:
            continue
        events.append((clipped.start, span.quantity))
        events.append((clipped.end, -span.quantity))
    # Ends sort before starts at the same instant: half-open windows.
    events.sort(key=lambda event: (event[0], event[1]))
    peak = 0
    running = 0
    for _instant, delta in events:
        running += delta
        peak = max(peak, running)
    return peak


def resource_commitments(
    store: Store,
    resource: Resource,
    window: Window,
    *,
    exclude_entry_id: int | None = None,
    exclude_session_id: int | None = None,
) -> list[Span]:
    """Every capacity consumer of a resource in ``window``, one list.

    Confirmed bookings, offered waitlist holds and scheduled class
    sessions all feed the same buffered peak logic, in both creation
    directions, so the rules cannot drift apart.
    """
    spans = confirmed_spans(store, resource, window)
    spans += offered_hold_spans(store, resource, window, exclude_entry_id=exclude_entry_id)
    spans += session_spans(store, resource, window, exclude_session_id=exclude_session_id)
    spans += exhibition_spans(store, resource, window)
    return spans


def exhibition_spans(store: Store, resource: Resource, window: Window) -> list[Span]:
    """An open exhibition holds its whole room for its window."""
    if resource.kind != "room":
        return []
    end_bound, start_bound = _overlap_bounds(resource, window)
    rows = store.all(
        "SELECT starts_at, ends_at, ? AS quantity FROM exhibitions"
        " WHERE room_resource_id = ? AND status = 'open'"
        " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
        (resource.capacity, resource.id, end_bound, start_bound),
    )
    return _spans(list(rows), resource, window, "exhibition")


def capacity_peak(
    store: Store,
    resource: Resource,
    window: Window,
    *,
    exclude_entry_id: int | None = None,
    exclude_session_id: int | None = None,
) -> int:
    """Peak committed usage of a resource inside ``window``."""
    spans = resource_commitments(
        store,
        resource,
        window,
        exclude_entry_id=exclude_entry_id,
        exclude_session_id=exclude_session_id,
    )
    return peak_usage(spans, resource, window)


def check_member_hands_on(store: Store, member_id: int, resource: Resource, window: Window) -> None:
    if resource.kind not in HANDS_ON_KINDS:
        return
    rows = store.all(
        "SELECT b.id AS id, r.kind AS kind FROM bookings b"
        " JOIN resources r ON r.id = b.resource_id"
        " WHERE b.member_id = ? AND b.status = 'confirmed'"
        " AND b.starts_at < ? AND ? < b.ends_at",
        (member_id, format_instant(window.end), format_instant(window.start)),
    )
    for row in rows:
        if str(row["kind"]) in HANDS_ON_KINDS:
            raise ConflictError(
                "member already holds a hands-on booking in that window",
                details={"booking_id": int(row["id"])},
            )
    session = store.one(
        "SELECT s.id AS session_id FROM class_sessions s"
        " JOIN enrolments e ON e.offering_id = s.offering_id"
        " WHERE e.member_id = ? AND e.status = 'enrolled'"
        " AND s.status = 'scheduled' AND s.starts_at < ? AND ? < s.ends_at"
        " ORDER BY s.starts_at, s.id LIMIT 1",
        (member_id, format_instant(window.end), format_instant(window.start)),
    )
    if session is not None:
        raise ConflictError(
            "member is in a class session in that window",
            details={"session_id": int(session["session_id"])},
        )


def check_kiln_loads(store: Store, resource: Resource, window: Window) -> None:
    """A kiln under a planned/firing/cooling load cannot also be booked."""
    if resource.kind != "kiln":
        return
    buffered = resource.buffered(window)
    end_bound, start_bound = _overlap_bounds(resource, window)
    rows = store.all(
        "SELECT id, starts_at, ends_at FROM kiln_loads WHERE kiln_resource_id = ?"
        " AND state IN ('planned', 'firing', 'cooling')"
        " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
        (resource.id, end_bound, start_bound),
    )
    for row in rows:
        load_window = Window(
            parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))
        )
        if resource.buffered(load_window).overlaps(buffered):
            raise ConflictError(
                "kiln already has a firing load in that window",
                details={"load_id": int(row["id"])},
            )


def maintenance_blockers(
    store: Store, resource: Resource, window: Window
) -> list[MaintenanceWindow]:
    return maintenance_overlapping(store, resource.id, resource.buffered(window))


def validate_booking_request(
    store: Store,
    *,
    member_id: int,
    resource_id: int,
    window: Window,
    quantity: int,
    moment: datetime,
) -> tuple[Member, Resource]:
    """Rules no amount of waiting can fix; shared by bookings and waitlist.

    Capacity and maintenance are deliberately not checked here: those are
    the blockers a waitlist entry waits out.
    """
    if window.start < moment:
        raise ValidationError("a booking cannot start in the past")
    if window.minutes < MIN_MINUTES:
        raise ValidationError(f"a booking must last at least {MIN_MINUTES} minutes")
    if quantity < 1:
        raise ValidationError("quantity must be at least 1")
    member = get_member(store, member_id)
    if member.status != "active":
        raise ConflictError(f"member {member_id} is {member.status}, not active")
    resource = get_resource(store, resource_id)
    if not resource.is_bookable:
        raise ConflictError(f"resource {resource_id} is {resource.status}")
    if window.minutes > MAX_MINUTES[resource.kind]:
        raise ValidationError(
            f"a {resource.kind} booking may last at most {MAX_MINUTES[resource.kind]} minutes"
        )
    if quantity > resource.capacity:
        raise ConflictError(
            f"quantity {quantity} exceeds capacity {resource.capacity}",
            details={"capacity": resource.capacity},
        )
    check_member_hands_on(store, member_id, resource, window)
    return member, resource
