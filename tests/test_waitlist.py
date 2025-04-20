from datetime import datetime, timezone

import pytest

from kilnkeeper.billing import member_balance_cents
from kilnkeeper.bookings import cancel_booking, create_booking
from kilnkeeper.errors import (
    ConflictError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
)
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.resources import add_maintenance, create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant
from kilnkeeper.waitlist import (
    cancel_entry,
    decline_entry,
    expire_waitlist,
    get_entry,
    join_waitlist,
    list_entries,
    queue_position,
)
from kilnkeeper.waitlist_claim import claim_entry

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


def test_cancel_offers_next_and_hold_blocks_walk_in(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking_id = book_wheel(memory_store, studio)
    entry = join(memory_store, studio)
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    offered = get_entry(memory_store, entry.id)  # type: ignore[attr-defined]
    assert offered.status == "offered"
    assert offered.offer_expires_at == format_instant(at(1, 13))
    # The held slot cannot be stolen by a walk-in booking.
    with pytest.raises(ConflictError, match="capacity"):
        create_booking(
            memory_store,
            member_id=studio["hopper"],
            resource_id=studio["wheel"],
            window=Window(at(2, 10), at(2, 12)),
            actor=ACTOR,
            now=NOW,
        )


def test_claim_creates_booking_and_charges_once(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking_id = book_wheel(memory_store, studio)
    entry = join(memory_store, studio)
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    booking = claim_entry(memory_store, entry.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert booking.member_id == studio["grace"]
    assert booking.price_cents == 1200
    assert member_balance_cents(memory_store, studio["grace"]) == 1200
    promoted = get_entry(memory_store, entry.id)  # type: ignore[attr-defined]
    assert promoted.status == "promoted"
    assert promoted.promoted_booking_id == booking.id
    with pytest.raises(StateTransitionError):
        claim_entry(memory_store, entry.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert member_balance_cents(memory_store, studio["grace"]) == 1200


def test_decline_reoffers_to_next_entry(memory_store: Store, studio: dict[str, int]) -> None:
    booking_id = book_wheel(memory_store, studio)
    first = join(memory_store, studio, "grace")
    second = join(memory_store, studio, "hopper")
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    decline_entry(memory_store, first.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert get_entry(memory_store, first.id).status == "declined"  # type: ignore[attr-defined]
    assert get_entry(memory_store, second.id).status == "offered"  # type: ignore[attr-defined]


def test_failed_claim_returns_entry_to_waiting(memory_store: Store, studio: dict[str, int]) -> None:
    booking_id = book_wheel(memory_store, studio)
    entry = join(memory_store, studio)
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    set_member_status(memory_store, studio["grace"], "paused", actor=ACTOR)
    with pytest.raises(ConflictError, match="not active"):
        claim_entry(memory_store, entry.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert get_entry(memory_store, entry.id).status == "waiting"  # type: ignore[attr-defined]


def test_sweep_expires_offer_and_reoffers(memory_store: Store, studio: dict[str, int]) -> None:
    booking_id = book_wheel(memory_store, studio)
    first = join(memory_store, studio, "grace")
    second = join(memory_store, studio, "hopper")
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    expired = expire_waitlist(memory_store, actor=ACTOR, now=at(1, 14))
    assert [e.id for e in expired] == [first.id]  # type: ignore[attr-defined]
    assert get_entry(memory_store, second.id).status == "offered"  # type: ignore[attr-defined]
    assert expire_waitlist(memory_store, actor=ACTOR, now=at(1, 14)) == []


def test_promote_fit_skips_oversized_entry(memory_store: Store, studio: dict[str, int]) -> None:
    create_booking(
        memory_store,
        member_id=studio["ada"],
        resource_id=studio["shelf"],
        window=Window(at(2, 9), at(4, 9)),
        quantity=3,
        actor=ACTOR,
        now=NOW,
    )
    extra = create_booking(
        memory_store,
        member_id=studio["ada"],
        resource_id=studio["shelf"],
        window=Window(at(2, 9), at(4, 9)),
        quantity=1,
        actor=ACTOR,
        now=NOW,
    )
    big = join_waitlist(
        memory_store,
        member_id=studio["grace"],
        resource_id=studio["shelf"],
        window=Window(at(2, 9), at(4, 9)),
        quantity=3,
        actor=ACTOR,
        now=NOW,
    )
    small = join_waitlist(
        memory_store,
        member_id=studio["hopper"],
        resource_id=studio["shelf"],
        window=Window(at(2, 9), at(4, 9)),
        quantity=1,
        actor=ACTOR,
        now=NOW,
    )
    cancel_booking(memory_store, extra.id, actor=ACTOR, now=NOW)
    offered = list_entries(memory_store, status="offered")
    assert [e.id for e in offered] == [small.id]
    assert get_entry(memory_store, big.id).status == "waiting"
    assert [e.id for e in list_entries(memory_store, status="offered")] == [small.id]


def test_stale_offer_does_not_block_direct_booking(
    memory_store: Store, studio: dict[str, int]
) -> None:
    booking_id = book_wheel(memory_store, studio)
    entry = join(memory_store, studio, "grace")
    cancel_booking(memory_store, booking_id, actor=ACTOR, now=NOW)
    assert get_entry(memory_store, entry.id).status == "offered"  # type: ignore[attr-defined]
    # Before the claim deadline the hold still blocks a direct booking.
    with pytest.raises(ConflictError, match="capacity"):
        create_booking(
            memory_store,
            member_id=studio["hopper"],
            resource_id=studio["wheel"],
            window=Window(at(2, 10), at(2, 12)),
            actor=ACTOR,
            now=at(1, 12),
        )
    # After it, the lazy sweep expires the offer and the booking lands.
    booking = create_booking(
        memory_store,
        member_id=studio["hopper"],
        resource_id=studio["wheel"],
        window=Window(at(2, 10), at(2, 12)),
        actor=ACTOR,
        now=at(2, 9),
    )
    assert booking.status == "confirmed"
    assert get_entry(memory_store, entry.id).status == "expired"  # type: ignore[attr-defined]


def _kiln_and_program(store: Store) -> tuple[int, int]:
    from kilnkeeper.programs import create_program

    kiln = create_resource(
        store, kind="kiln", name="Kiln 1", actor=ACTOR, capacity=4, max_temp_c=1300
    )
    program = create_program(
        store, name="Bisque", kind="bisque", target_temp_c=1000, ramp_c_per_hour=100, actor=ACTOR
    )
    return kiln.id, program.id


def test_offered_kiln_hold_blocks_plan_load(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.loads import plan_load

    kiln_id, program_id = _kiln_and_program(memory_store)
    window = Window(at(3, 10), at(3, 22))
    booking = create_booking(
        memory_store,
        member_id=studio["ada"],
        resource_id=kiln_id,
        window=window,
        quantity=4,
        actor=ACTOR,
        now=NOW,
    )
    entry = join_waitlist(
        memory_store,
        member_id=studio["grace"],
        resource_id=kiln_id,
        window=window,
        quantity=4,
        actor=ACTOR,
        now=NOW,
    )
    cancel_booking(memory_store, booking.id, actor=ACTOR, now=NOW)
    assert get_entry(memory_store, entry.id).status == "offered"
    with pytest.raises(ConflictError) as caught:
        plan_load(
            memory_store,
            kiln_resource_id=kiln_id,
            program_id=program_id,
            window=window,
            actor=ACTOR,
            now=NOW,
        )
    assert caught.value.details["waitlist_entry_id"] == entry.id


def test_cancel_load_promotes_waitlist(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.loads import cancel_load, plan_load

    kiln_id, program_id = _kiln_and_program(memory_store)
    window = Window(at(3, 10), at(3, 22))
    load = plan_load(
        memory_store,
        kiln_resource_id=kiln_id,
        program_id=program_id,
        window=window,
        actor=ACTOR,
        now=NOW,
    )
    entry = join_waitlist(
        memory_store,
        member_id=studio["grace"],
        resource_id=kiln_id,
        window=window,
        quantity=4,
        actor=ACTOR,
        now=NOW,
    )
    assert get_entry(memory_store, entry.id).status == "waiting"
    cancel_load(memory_store, load.id, actor=ACTOR, now=NOW)
    assert get_entry(memory_store, entry.id).status == "offered"


def test_join_refuses_expiry_outside_window(memory_store: Store, studio: dict[str, int]) -> None:
    book_wheel(memory_store, studio)
    with pytest.raises(ValidationError, match="in the future"):
        join_waitlist(
            memory_store,
            member_id=studio["grace"],
            resource_id=studio["wheel"],
            window=Window(at(2, 10), at(2, 12)),
            actor=ACTOR,
            now=NOW,
            expires_at=NOW,
        )
    with pytest.raises(ValidationError, match="after the window starts"):
        join_waitlist(
            memory_store,
            member_id=studio["grace"],
            resource_id=studio["wheel"],
            window=Window(at(2, 10), at(2, 12)),
            actor=ACTOR,
            now=NOW,
            expires_at=at(2, 11),
        )


def test_cancel_waiting_entry_and_terminal_refused(
    memory_store: Store, studio: dict[str, int]
) -> None:
    book_wheel(memory_store, studio)
    entry = join(memory_store, studio)
    cancelled = cancel_entry(memory_store, entry.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert cancelled.status == "cancelled"
    with pytest.raises(StateTransitionError, match="cannot be cancelled"):
        cancel_entry(memory_store, entry.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]


def test_promote_validates_offer_hours_and_decline_needs_offer(
    memory_store: Store, studio: dict[str, int]
) -> None:
    from kilnkeeper.waitlist import promote_waitlist

    book_wheel(memory_store, studio)
    entry = join(memory_store, studio)
    with pytest.raises(ValidationError, match="offer_hours"):
        promote_waitlist(memory_store, studio["wheel"], actor=ACTOR, now=NOW, offer_hours=0)
    with pytest.raises(StateTransitionError, match="cannot be declined"):
        decline_entry(memory_store, entry.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]


def test_promote_expires_stale_and_short_claim_entries(
    memory_store: Store, studio: dict[str, int]
) -> None:
    from kilnkeeper.waitlist import promote_waitlist

    with memory_store.transaction():
        stale = insert_entry(memory_store, studio, "grace")
    assert promote_waitlist(memory_store, studio["wheel"], actor=ACTOR, now=at(2, 11)) == []
    assert get_entry(memory_store, stale).status == "expired"
    with memory_store.transaction():
        short = insert_entry(memory_store, studio, "hopper")
    assert promote_waitlist(memory_store, studio["wheel"], actor=ACTOR, now=at(2, 9, 45)) == []
    assert get_entry(memory_store, short).status == "expired"
