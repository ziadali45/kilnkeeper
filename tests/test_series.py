import itertools
from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.billing import member_balance_cents as member_balance
from kilnkeeper.bookings import cancel_booking, create_booking, get_booking
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import Member, create_member
from kilnkeeper.resources import Resource, create_resource
from kilnkeeper.series import create_series, series_bookings
from kilnkeeper.series_ops import (
    cancel_series,
    list_exceptions,
    move_occurrence,
    show_series,
    skip_occurrence,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window
from kilnkeeper.waitlist import get_entry, join_waitlist

UTC = timezone.utc
NOW = datetime(2027, 3, 1, 9, 0, tzinfo=UTC)
_COUNTER = itertools.count(1)


def make_member(store: Store, email: str | None = None) -> Member:
    number = next(_COUNTER)
    return create_member(
        store,
        name=f"Member {number}",
        email=email or f"member{number}@example.org",
        actor="sam",
    )


def make_resource(store: Store, capacity: int = 1) -> Resource:
    number = next(_COUNTER)
    return create_resource(
        store,
        kind="wheel",
        name=f"Wheel {number}",
        actor="sam",
        capacity=capacity,
        hourly_rate_cents=600,
    )


# Mondays 10:00 Berlin from 2027-03-22 (09:00 UTC), 2 hours, 1200 cents.
FIRST = Window(datetime(2027, 3, 22, 9, 0, tzinfo=UTC), datetime(2027, 3, 22, 11, 0, tzinfo=UTC))


def _series(store: Store, **overrides: object):  # type: ignore[no-untyped-def]
    member = make_member(store)
    wheel = make_resource(store)
    kwargs: dict[str, object] = {
        "member_id": member.id,
        "resource_id": wheel.id,
        "first_window": FIRST,
        "timezone_name": "Europe/Berlin",
        "count": 4,
        "actor": "sam",
        "now": NOW,
    }
    kwargs.update(overrides)
    return member, wheel, create_series(store, **kwargs)  # type: ignore[arg-type]


def test_create_materialises_and_charges_each_occurrence(store: Store) -> None:
    member, _, result = _series(store)
    assert len(result.bookings) == 4
    assert [b.occurrence_date for b in result.bookings] == [
        "2027-03-22",
        "2027-03-29",
        "2027-04-05",
        "2027-04-12",
    ]
    # Wall time kept across DST: second occurrence starts 08:00 UTC.
    assert result.bookings[1].window.start == datetime(2027, 3, 29, 8, 0, tzinfo=UTC)
    assert member_balance(store, member.id) == 4 * 1200


def test_all_or_nothing_names_failing_date(store: Store) -> None:
    member = make_member(store)
    wheel = make_resource(store, capacity=1)
    other = make_member(store, "b@example.com")
    create_booking(
        store,
        member_id=other.id,
        resource_id=wheel.id,
        window=Window(
            datetime(2027, 3, 29, 8, 0, tzinfo=UTC), datetime(2027, 3, 29, 10, 0, tzinfo=UTC)
        ),
        actor="sam",
        now=NOW,
    )
    with pytest.raises(ConflictError) as caught:
        create_series(
            store,
            member_id=member.id,
            resource_id=wheel.id,
            first_window=FIRST,
            timezone_name="Europe/Berlin",
            count=4,
            actor="sam",
            now=NOW,
        )
    assert caught.value.details["occurrence_date"] == "2027-03-29"
    assert member_balance(store, member.id) == 0
    assert store.one("SELECT COUNT(*) AS n FROM booking_series")["n"] == 0


def test_partial_reports_and_records_skips(store: Store) -> None:
    member = make_member(store)
    wheel = make_resource(store, capacity=1)
    other = make_member(store, "b@example.com")
    create_booking(
        store,
        member_id=other.id,
        resource_id=wheel.id,
        window=Window(
            datetime(2027, 3, 29, 8, 0, tzinfo=UTC), datetime(2027, 3, 29, 10, 0, tzinfo=UTC)
        ),
        actor="sam",
        now=NOW,
    )
    result = create_series(
        store,
        member_id=member.id,
        resource_id=wheel.id,
        first_window=FIRST,
        timezone_name="Europe/Berlin",
        count=4,
        actor="sam",
        now=NOW,
        allow_partial=True,
    )
    assert len(result.bookings) == 3
    assert [s["occurrence_date"] for s in result.skipped] == ["2027-03-29"]
    assert result.to_dict()["_exit_status"] == 1
    exceptions = list_exceptions(store, result.series.id)
    assert [(e.kind, e.occurrence_date) for e in exceptions] == [("skip", "2027-03-29")]


def test_request_id_idempotent_and_mismatch_conflicts(store: Store) -> None:
    member, wheel, result = _series(store, request_id="req-1")
    again = create_series(
        store,
        member_id=member.id,
        resource_id=wheel.id,
        first_window=FIRST,
        timezone_name="Europe/Berlin",
        count=4,
        actor="sam",
        now=NOW,
        request_id="req-1",
    )
    assert again.series.id == result.series.id
    assert member_balance(store, member.id) == 4 * 1200
    with pytest.raises(ConflictError):
        create_series(
            store,
            member_id=member.id,
            resource_id=wheel.id,
            first_window=FIRST,
            timezone_name="Europe/Berlin",
            count=5,
            actor="sam",
            now=NOW,
            request_id="req-1",
        )


def test_skip_waive_and_direct_cancel_exception(store: Store) -> None:
    member, _, result = _series(store)
    late_now = datetime(2027, 3, 21, 10, 0, tzinfo=UTC)  # <24h before first
    exception = skip_occurrence(
        store, result.series.id, "2027-03-22", actor="sam", waive_fee=True, now=late_now
    )
    assert exception.kind == "skip"
    assert member_balance(store, member.id) == 3 * 1200  # fee waived
    with pytest.raises(ConflictError):
        skip_occurrence(store, result.series.id, "2027-03-22", actor="sam", now=late_now)
    with pytest.raises(ValidationError):
        skip_occurrence(store, result.series.id, "2027-03-23", actor="sam", now=late_now)
    second = result.bookings[1]
    cancel_booking(store, second.id, actor="sam", now=NOW)
    kinds = [(e.kind, e.occurrence_date) for e in list_exceptions(store, result.series.id)]
    assert ("skip", "2027-03-29") in kinds


def test_move_atomic_and_fee_free(store: Store) -> None:
    member, _, result = _series(store)
    new_window = Window(
        datetime(2027, 3, 30, 8, 0, tzinfo=UTC), datetime(2027, 3, 30, 10, 0, tzinfo=UTC)
    )
    exception = move_occurrence(
        store, result.series.id, "2027-03-29", new_window=new_window, actor="sam", now=NOW
    )
    assert exception.kind == "move"
    assert get_booking(store, result.bookings[1].id).status == "cancelled"
    assert member_balance(store, member.id) == 4 * 1200
    # Moving onto a full slot fails and leaves the occurrence intact.
    blocker_window = Window(
        datetime(2027, 4, 5, 8, 0, tzinfo=UTC), datetime(2027, 4, 5, 10, 0, tzinfo=UTC)
    )
    with pytest.raises(ConflictError):
        move_occurrence(
            store,
            result.series.id,
            "2027-04-12",
            new_window=blocker_window,
            actor="sam",
            now=NOW,
        )
    assert get_booking(store, result.bookings[3].id).status == "confirmed"


def test_move_overlapping_waitlisted_slot_succeeds(store: Store) -> None:
    _member, wheel, result = _series(store)
    grace = make_member(store, "grace@example.org")
    occurrence = result.bookings[1]  # 2027-03-29 08:00-10:00 UTC
    entry = join_waitlist(
        store,
        member_id=grace.id,
        resource_id=wheel.id,
        window=occurrence.window,
        actor="sam",
        now=NOW,
    )
    # Overlapping move: the waitlist must not be offered the slot first.
    moved = Window(
        datetime(2027, 3, 29, 9, 0, tzinfo=UTC), datetime(2027, 3, 29, 11, 0, tzinfo=UTC)
    )
    exception = move_occurrence(
        store, result.series.id, "2027-03-29", new_window=moved, actor="sam", now=NOW
    )
    assert exception.kind == "move"
    assert get_entry(store, entry.id).status == "waiting"


def test_move_to_disjoint_window_offers_old_slot(store: Store) -> None:
    _member, wheel, result = _series(store)
    grace = make_member(store, "grace@example.org")
    entry = join_waitlist(
        store,
        member_id=grace.id,
        resource_id=wheel.id,
        window=result.bookings[1].window,
        actor="sam",
        now=NOW,
    )
    disjoint = Window(
        datetime(2027, 3, 30, 8, 0, tzinfo=UTC), datetime(2027, 3, 30, 10, 0, tzinfo=UTC)
    )
    move_occurrence(
        store, result.series.id, "2027-03-29", new_window=disjoint, actor="sam", now=NOW
    )
    assert get_entry(store, entry.id).status == "offered"


def test_cancel_series_future_only_and_derived_completion(store: Store) -> None:
    member, _, result = _series(store)
    mid = datetime(2027, 4, 1, 9, 0, tzinfo=UTC)
    cancelled = cancel_series(store, result.series.id, actor="sam", now=mid)
    assert cancelled.status == "cancelled"
    statuses = [b.status for b in series_bookings(store, result.series.id)]
    assert statuses == ["confirmed", "confirmed", "cancelled", "cancelled"]
    assert member_balance(store, member.id) == 2 * 1200
    with pytest.raises(ConflictError):
        cancel_series(store, result.series.id, actor="sam", now=mid)
    _, _, other = _series(store, count=1)
    after = FIRST.end + timedelta(days=1)
    assert show_series(store, other.series.id, now=after)["status"] == "completed"


def test_partial_series_with_zero_bookings_refused(store: Store) -> None:
    from kilnkeeper.members import set_member_status

    member = make_member(store)
    wheel = make_resource(store, capacity=1)
    set_member_status(store, member.id, "paused", actor="sam")
    with pytest.raises(ConflictError):
        create_series(
            store,
            member_id=member.id,
            resource_id=wheel.id,
            first_window=FIRST,
            timezone_name="Europe/Berlin",
            count=3,
            actor="sam",
            now=NOW,
            allow_partial=True,
            request_id="req-zero",
        )
    assert store.one("SELECT COUNT(*) AS n FROM booking_series")["n"] == 0


def test_move_with_different_duration_refused(store: Store) -> None:
    _member, _wheel, result = _series(store)
    longer = Window(
        datetime(2027, 3, 30, 8, 0, tzinfo=UTC), datetime(2027, 3, 30, 12, 0, tzinfo=UTC)
    )
    with pytest.raises(ValidationError):
        move_occurrence(
            store, result.series.id, "2027-03-29", new_window=longer, actor="sam", now=NOW
        )
    assert get_booking(store, result.bookings[1].id).status == "confirmed"


def test_partial_replay_keeps_skipped_and_cancelled_refused(store: Store) -> None:
    member = make_member(store)
    other = make_member(store)
    wheel = make_resource(store)
    create_booking(
        store,
        member_id=other.id,
        resource_id=wheel.id,
        window=Window(
            datetime(2027, 3, 29, 8, 0, tzinfo=UTC), datetime(2027, 3, 29, 10, 0, tzinfo=UTC)
        ),
        actor="sam",
        now=NOW,
    )
    kwargs = {
        "member_id": member.id,
        "resource_id": wheel.id,
        "first_window": FIRST,
        "timezone_name": "Europe/Berlin",
        "count": 4,
        "actor": "sam",
        "now": NOW,
        "request_id": "req-partial",
    }
    result = create_series(store, allow_partial=True, **kwargs)  # type: ignore[arg-type]
    assert len(result.skipped) == 1
    replay = create_series(store, allow_partial=True, **kwargs)  # type: ignore[arg-type]
    assert replay.series.id == result.series.id
    assert [s["occurrence_date"] for s in replay.skipped] == ["2027-03-29"]
    with pytest.raises(ConflictError):
        create_series(store, allow_partial=False, **kwargs)  # type: ignore[arg-type]
    cancel_series(store, result.series.id, actor="sam", now=NOW)
    with pytest.raises(ConflictError):
        create_series(store, allow_partial=True, **kwargs)  # type: ignore[arg-type]


def test_cancel_series_cancels_moved_replacement(store: Store) -> None:
    _member, _wheel, result = _series(store)
    exception = move_occurrence(
        store,
        result.series.id,
        "2027-03-29",
        new_window=Window(
            datetime(2027, 3, 30, 8, 0, tzinfo=UTC), datetime(2027, 3, 30, 10, 0, tzinfo=UTC)
        ),
        actor="sam",
        now=NOW,
    )
    assert exception.booking_id is not None
    shown = show_series(store, result.series.id, now=NOW)
    assert exception.booking_id in [b["id"] for b in shown["bookings"]]  # type: ignore[union-attr]
    cancel_series(store, result.series.id, actor="sam", waive_fees=True, now=NOW)
    assert get_booking(store, exception.booking_id).status == "cancelled"
