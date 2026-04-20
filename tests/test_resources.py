from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.resources import (
    add_maintenance,
    create_resource,
    list_resources,
    maintenance_overlapping,
    set_resource_status,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "studio-manager"
UTC = timezone.utc


def at(hour: int) -> datetime:
    return datetime(2026, 3, 2, hour, tzinfo=UTC)


def test_create_wheel_and_kiln(memory_store: Store) -> None:
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    kiln = create_resource(
        memory_store, kind="kiln", name="Big Kiln", actor=ACTOR, capacity=12, max_temp_c=1300
    )
    assert wheel.is_bookable and kiln.capacity == 12
    assert [r.name for r in list_resources(memory_store, kind="kiln")] == ["Big Kiln"]


def test_kind_specific_rules(memory_store: Store) -> None:
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="wheel", name="W", actor=ACTOR, capacity=2)
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="kiln", name="K", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="shelf", name="S", actor=ACTOR, max_temp_c=900)
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="sauna", name="S", actor=ACTOR)
    # Zero/negative kiln temperatures are domain errors, not DB CHECK crashes.
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="kiln", name="K0", actor=ACTOR, max_temp_c=0)
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="kiln", name="K1", actor=ACTOR, max_temp_c=-50)
    with pytest.raises(ValidationError):
        create_resource(memory_store, kind="shelf", name="Huge", actor=ACTOR, capacity=10**9)


def test_duplicate_kind_and_name_conflicts(memory_store: Store) -> None:
    create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    with pytest.raises(ConflictError):
        create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    # Same name under a different kind is a different resource.
    create_resource(memory_store, kind="table", name="Wheel 1", actor=ACTOR)


def test_retired_resource_stays_retired(memory_store: Store) -> None:
    wheel = create_resource(memory_store, kind="wheel", name="Old", actor=ACTOR)
    set_resource_status(memory_store, wheel.id, "retired", actor=ACTOR)
    with pytest.raises(ConflictError):
        set_resource_status(memory_store, wheel.id, "in_service", actor=ACTOR)


def test_buffers_widen_window(memory_store: Store) -> None:
    wheel = create_resource(
        memory_store,
        kind="wheel",
        name="Wheel 1",
        actor=ACTOR,
        setup_minutes=10,
        cleanup_minutes=20,
    )
    buffered = wheel.buffered(Window(at(10), at(12)))
    assert buffered.start == at(10) - timedelta(minutes=10)
    assert buffered.end == at(12) + timedelta(minutes=20)


def test_maintenance_windows_overlap_query(memory_store: Store) -> None:
    kiln = create_resource(
        memory_store, kind="kiln", name="Kiln", actor=ACTOR, capacity=8, max_temp_c=1250
    )
    add_maintenance(
        memory_store, kiln.id, Window(at(9), at(17)), reason="element replacement", actor=ACTOR
    )
    assert len(maintenance_overlapping(memory_store, kiln.id, Window(at(16), at(18)))) == 1
    assert maintenance_overlapping(memory_store, kiln.id, Window(at(17), at(18))) == []
    with pytest.raises(ValidationError):
        add_maintenance(memory_store, kiln.id, Window(at(9), at(10)), reason=" ", actor=ACTOR)


def test_maintenance_and_open_show_refuse_each_other(memory_store: Store) -> None:
    from kilnkeeper.exhibitions import create_exhibition, open_exhibition

    room = create_resource(memory_store, kind="room", name="Gallery", actor=ACTOR)
    show = create_exhibition(
        memory_store,
        name="Spring",
        room_resource_id=room.id,
        window=Window(at(10), at(18)),
        actor=ACTOR,
    )
    open_exhibition(memory_store, show.id, actor=ACTOR)
    with pytest.raises(ConflictError, match="open exhibition"):
        add_maintenance(memory_store, room.id, Window(at(12), at(13)), reason="repair", actor=ACTOR)
