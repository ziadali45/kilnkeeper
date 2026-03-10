from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.bookings import cancel_booking, create_booking, list_bookings
from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.resources import add_maintenance, create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "front-desk"
UTC = timezone.utc
NOW = datetime(2026, 3, 1, 9, tzinfo=UTC)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    grace = create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 1", actor=ACTOR, hourly_rate_cents=600
    )
    shelf = create_resource(memory_store, kind="shelf", name="Shelf A", actor=ACTOR, capacity=4)
    return {"ada": ada.id, "grace": grace.id, "wheel": wheel.id, "shelf": shelf.id}


def book(store: Store, ids: dict[str, int], **overrides: object) -> object:
    kwargs: dict[str, object] = {
        "member_id": ids["ada"],
        "resource_id": ids["wheel"],
        "window": Window(at(2, 10), at(2, 12)),
        "actor": ACTOR,
        "now": NOW,
    }
    kwargs.update(overrides)
    return create_booking(store, **kwargs)  # type: ignore[arg-type]


def test_booking_prices_by_the_minute(memory_store: Store, studio: dict[str, int]) -> None:
    booking = book(memory_store, studio)
    assert booking.price_cents == 1200  # type: ignore[attr-defined]
    assert booking.status == "confirmed"  # type: ignore[attr-defined]


def test_overlapping_wheel_booking_conflicts(memory_store: Store, studio: dict[str, int]) -> None:
    book(memory_store, studio)
    with pytest.raises(ConflictError):
        book(
            memory_store,
            studio,
            member_id=studio["grace"],
            window=Window(at(2, 11), at(2, 13)),
        )
    # Touching windows are fine.
    book(memory_store, studio, member_id=studio["grace"], window=Window(at(2, 12), at(2, 14)))


def test_cleanup_buffer_blocks_next_booking(memory_store: Store, studio: dict[str, int]) -> None:
    wheel = create_resource(
        memory_store, kind="wheel", name="Wheel 2", actor=ACTOR, cleanup_minutes=30
    )
    book(memory_store, studio, resource_id=wheel.id)
    with pytest.raises(ConflictError):
        book(
            memory_store,
            studio,
            member_id=studio["grace"],
            resource_id=wheel.id,
            window=Window(at(2, 12), at(2, 14)),
        )
    book(
        memory_store,
        studio,
        member_id=studio["grace"],
        resource_id=wheel.id,
        window=Window(at(2, 12, 30), at(2, 14)),
    )


def test_shelf_capacity_is_peak_not_sum(memory_store: Store, studio: dict[str, int]) -> None:
    book(
        memory_store,
        studio,
        resource_id=studio["shelf"],
        window=Window(at(2, 9), at(4, 9)),
        quantity=3,
    )
    # Overlaps the first booking: 3 + 2 > 4.
    with pytest.raises(ConflictError):
        book(
            memory_store,
            studio,
            member_id=studio["grace"],
            resource_id=studio["shelf"],
            window=Window(at(3, 9), at(5, 9)),
            quantity=2,
        )
    # Starts when the first ends: no peak conflict.
    book(
        memory_store,
        studio,
        member_id=studio["grace"],
        resource_id=studio["shelf"],
        window=Window(at(4, 9), at(6, 9)),
        quantity=4,
    )


def test_member_cannot_double_book_hands_on(memory_store: Store, studio: dict[str, int]) -> None:
    other_wheel = create_resource(memory_store, kind="wheel", name="Wheel 9", actor=ACTOR)
    book(memory_store, studio)
    with pytest.raises(ConflictError):
        book(memory_store, studio, resource_id=other_wheel.id, window=Window(at(2, 11), at(2, 12)))
    # A shelf booking at the same time is unattended and allowed.
    book(memory_store, studio, resource_id=studio["shelf"], window=Window(at(2, 11), at(2, 12)))


def test_maintenance_and_inactive_member_block(memory_store: Store, studio: dict[str, int]) -> None:
    add_maintenance(
        memory_store,
        studio["wheel"],
        Window(at(2, 0), at(3, 0)),
        reason="motor service",
        actor=ACTOR,
    )
    with pytest.raises(ConflictError):
        book(memory_store, studio)
    set_member_status(memory_store, studio["grace"], "paused", actor=ACTOR)
    with pytest.raises(ConflictError):
        book(
            memory_store,
            studio,
            member_id=studio["grace"],
            resource_id=studio["shelf"],
            window=Window(at(5, 10), at(5, 12)),
        )


def test_past_and_overlong_bookings_refused(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        book(memory_store, studio, window=Window(at(1, 8), at(1, 10)))
    with pytest.raises(ValidationError):
        book(memory_store, studio, window=Window(at(2, 10), at(2, 15)))


def test_cancellation_fee_policy(memory_store: Store, studio: dict[str, int]) -> None:
    early = book(memory_store, studio, window=Window(at(5, 10), at(5, 12)))
    cancelled = cancel_booking(memory_store, early.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert cancelled.cancellation_fee_cents == 0

    late = book(memory_store, studio, window=Window(at(2, 10), at(2, 12)))
    cancelled = cancel_booking(  # type: ignore[attr-defined]
        memory_store, late.id, actor=ACTOR, now=at(2, 10) - timedelta(hours=2)
    )
    assert cancelled.cancellation_fee_cents == 600
    with pytest.raises(ConflictError):
        cancel_booking(memory_store, late.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert len(list_bookings(memory_store, status="cancelled")) == 2


def test_booking_request_id_replays(memory_store: Store, studio: dict[str, int]) -> None:
    first = book(memory_store, studio, request_id="book-1")
    again = book(memory_store, studio, request_id="book-1")
    assert again.id == first.id  # type: ignore[attr-defined]
    charges = memory_store.scalar("SELECT COUNT(*) FROM charges WHERE kind = 'booking'")
    assert charges == 1
    with pytest.raises(ConflictError):
        book(memory_store, studio, request_id="book-1", quantity=2)


def test_booking_promo_and_gift_tender(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.promos import create_rule

    create_rule(
        memory_store, name="Wheel", actor=ACTOR, code="WHEEL25", percent=25, scope="booking"
    )
    issued = issue_gift_card(memory_store, amount_cents=5000, actor=ACTOR, now=NOW)
    assert issued.code is not None
    booking = book(memory_store, studio, promo_codes=["WHEEL25"], gift_card=issued.code)
    assert booking.price_cents == 900  # type: ignore[attr-defined]
    assert booking.promo_discount_cents == 300  # type: ignore[attr-defined]
    assert member_balance_cents(memory_store, studio["ada"]) == 0
    assert card_balance(memory_store, issued.card.id) == 4100
    cancelled = cancel_booking(memory_store, booking.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    assert cancelled.status == "cancelled"
    assert card_balance(memory_store, issued.card.id) == 5000
    assert member_balance_cents(memory_store, studio["ada"]) == 0


def test_late_cancel_nets_fee_when_card_frozen(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.billing import member_balance_cents
    from kilnkeeper.gift_cards import card_balance
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.gift_lifecycle import freeze_card

    issued = issue_gift_card(memory_store, amount_cents=5000, actor=ACTOR, now=NOW)
    booking = book(memory_store, studio, gift_card=issued.code)
    assert card_balance(memory_store, issued.card.id) == 3800
    freeze_card(memory_store, issued.card.id, actor=ACTOR, reason="lost")
    cancelled = cancel_booking(memory_store, booking.id, actor=ACTOR, now=at(2, 9))  # type: ignore[attr-defined]
    assert cancelled.status == "cancelled"
    assert cancelled.cancellation_fee_cents == 600
    assert card_balance(memory_store, issued.card.id) == 4400
    assert member_balance_cents(memory_store, studio["ada"]) == 0


def test_expired_promo_code_raises_instead_of_full_price(
    memory_store: Store, studio: dict[str, int]
) -> None:
    from kilnkeeper.promos import create_rule

    create_rule(
        memory_store,
        name="Old",
        actor=ACTOR,
        code="OLD10",
        percent=10,
        scope="booking",
        ends_at=NOW,
    )
    with pytest.raises(ValidationError, match="not currently valid"):
        book(memory_store, studio, promo_codes=["OLD10"])


def test_booking_replay_rejects_different_promo_terms(
    memory_store: Store, studio: dict[str, int]
) -> None:
    from kilnkeeper.promos import create_rule

    create_rule(
        memory_store, name="Wheel", actor=ACTOR, code="WHEEL10", percent=10, scope="booking"
    )
    booking = book(memory_store, studio, promo_codes=["WHEEL10"], request_id="book-9")
    replay = book(memory_store, studio, promo_codes=["WHEEL10"], request_id="book-9")
    assert replay.id == booking.id  # type: ignore[attr-defined]
    with pytest.raises(ConflictError, match="different booking"):
        book(memory_store, studio, request_id="book-9")


def test_booking_time_guards(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.bookings import complete_booking

    booking = book(memory_store, studio)
    with pytest.raises(ConflictError, match="has not started"):
        complete_booking(memory_store, booking.id, actor=ACTOR, now=NOW)  # type: ignore[attr-defined]
    with pytest.raises(ConflictError, match="has ended"):
        cancel_booking(memory_store, booking.id, actor=ACTOR, now=at(2, 12))  # type: ignore[attr-defined]
    done = complete_booking(memory_store, booking.id, actor=ACTOR, now=at(2, 10))  # type: ignore[attr-defined]
    assert done.status == "completed"
