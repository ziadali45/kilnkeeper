from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ValidationError
from kilnkeeper.exhibitions import create_exhibition, get_exhibition, list_exhibitions
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "desk"
START = datetime(2027, 5, 1, 10, tzinfo=UTC)


def _room(store: Store) -> int:
    return create_resource(store, kind="room", name="Gallery", actor=ACTOR).id


def _show(store: Store, room_id: int, **overrides: object):  # type: ignore[no-untyped-def]
    kwargs: dict[str, object] = {
        "name": "Spring Show",
        "room_resource_id": room_id,
        "window": Window(START, START + timedelta(days=3)),
        "actor": ACTOR,
    }
    kwargs.update(overrides)
    return create_exhibition(store, **kwargs)  # type: ignore[arg-type]


def test_create_draft_exhibition(memory_store: Store) -> None:
    room_id = _room(memory_store)
    show = _show(memory_store, room_id, entry_fee_cents=500, commission_percent=20)
    assert show.status == "draft"
    assert get_exhibition(memory_store, show.id).entry_fee_cents == 500
    assert [item.id for item in list_exhibitions(memory_store)] == [show.id]
    assert list_exhibitions(memory_store, status="open") == []


def test_exhibition_needs_a_room(memory_store: Store) -> None:
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    with pytest.raises(ValidationError, match="not a room"):
        _show(memory_store, wheel.id)
    with pytest.raises(ValidationError, match="commission"):
        _show(memory_store, _room(memory_store), commission_percent=101)


def test_open_commits_room_and_close_releases(memory_store: Store) -> None:
    from kilnkeeper.bookings import create_booking
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.exhibitions import cancel_exhibition, close_exhibition, open_exhibition
    from kilnkeeper.members import create_member

    room_id = _room(memory_store)
    show = _show(memory_store, room_id)
    opened = open_exhibition(memory_store, show.id, actor=ACTOR)
    assert opened.status == "open"
    other = _show(memory_store, room_id, name="Clash")
    with pytest.raises(ConflictError, match="already committed"):
        open_exhibition(memory_store, other.id, actor=ACTOR)
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    with pytest.raises(ConflictError):
        create_booking(
            memory_store,
            member_id=member.id,
            resource_id=room_id,
            window=Window(START + timedelta(hours=1), START + timedelta(hours=2)),
            actor=ACTOR,
            now=START - timedelta(days=1),
        )
    assert close_exhibition(memory_store, show.id, actor=ACTOR).status == "closed"
    assert cancel_exhibition(memory_store, other.id, actor=ACTOR, reason="dropped").status == (
        "cancelled"
    )
