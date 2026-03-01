from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ConflictError
from kilnkeeper.kiln_maintenance import (
    all_kiln_health,
    kiln_health,
    list_service_records,
    record_service,
    set_profile,
)
from kilnkeeper.loads import plan_load
from kilnkeeper.programs import create_program
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "desk"
NOW = datetime(2027, 1, 10, 9, 0, tzinfo=UTC)


def seed_kiln(memory_store: Store) -> tuple[int, int]:
    kiln = create_resource(
        memory_store,
        kind="kiln",
        name="Kiln 1",
        actor=ACTOR,
        capacity=20,
        max_temp_c=1300,
    )
    program = create_program(
        memory_store,
        name="Bisque",
        kind="bisque",
        target_temp_c=1000,
        ramp_c_per_hour=150,
        actor=ACTOR,
    )
    return kiln.id, program.id


def test_unknown_without_profile(memory_store: Store) -> None:
    kiln_id, _program = seed_kiln(memory_store)
    health = kiln_health(memory_store, kiln_id)
    assert health.status == "unknown"
    assert health.firings_since_service is None
    assert [item.kiln_resource_id for item in all_kiln_health(memory_store)] == [kiln_id]


def test_baseline_wear_drives_status(memory_store: Store) -> None:
    kiln_id, _program = seed_kiln(memory_store)
    set_profile(
        memory_store,
        kiln_id,
        element_interval_firings=10,
        actor=ACTOR,
        warn_percent=80,
        baseline_firings=7,
    )
    assert kiln_health(memory_store, kiln_id).status == "ok"
    set_profile(
        memory_store,
        kiln_id,
        element_interval_firings=10,
        actor=ACTOR,
        warn_percent=70,
    )
    health = kiln_health(memory_store, kiln_id)
    assert health.status == "due_soon"
    assert health.remaining_firings == 3


def test_overdue_blocks_plan_until_override_or_service(memory_store: Store) -> None:
    kiln_id, program_id = seed_kiln(memory_store)
    set_profile(
        memory_store,
        kiln_id,
        element_interval_firings=5,
        actor=ACTOR,
        baseline_firings=5,
    )
    assert kiln_health(memory_store, kiln_id).status == "overdue"
    window = Window(NOW, NOW + timedelta(hours=12))
    with pytest.raises(ConflictError):
        plan_load(
            memory_store,
            kiln_resource_id=kiln_id,
            program_id=program_id,
            window=window,
            actor=ACTOR,
        )
    load = plan_load(
        memory_store,
        kiln_resource_id=kiln_id,
        program_id=program_id,
        window=window,
        actor=ACTOR,
        maintenance_override_reason="elements on order, firing is low-temp",
    )
    assert load.state == "planned"
    record_service(memory_store, kiln_id, kind="element_change", actor=ACTOR)
    health = kiln_health(memory_store, kiln_id)
    assert health.status == "ok"
    assert health.firings_since_service == 0
    assert list_service_records(memory_store, kiln_id)[0].kind == "element_change"


def test_baseline_firings_update_applies(memory_store: Store) -> None:
    kiln_id, _program = seed_kiln(memory_store)
    set_profile(memory_store, kiln_id, element_interval_firings=10, actor=ACTOR)
    assert kiln_health(memory_store, kiln_id).firings_since_service == 0
    set_profile(memory_store, kiln_id, element_interval_firings=10, actor=ACTOR, baseline_firings=9)
    health = kiln_health(memory_store, kiln_id)
    assert health.firings_since_service == 9
    # Omitting it on a later update keeps the baseline.
    set_profile(memory_store, kiln_id, element_interval_firings=20, actor=ACTOR)
    assert kiln_health(memory_store, kiln_id).firings_since_service == 9


def test_profile_and_service_validation(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.resources import create_resource

    kiln_id, _program = seed_kiln(memory_store)
    wheel = create_resource(memory_store, kind="wheel", name="W1", actor=ACTOR)
    with pytest.raises(ValidationError, match="greater than zero"):
        set_profile(memory_store, kiln_id, element_interval_firings=0, actor=ACTOR)
    with pytest.raises(ValidationError, match="between 1 and 100"):
        set_profile(memory_store, kiln_id, element_interval_firings=10, actor=ACTOR, warn_percent=0)
    with pytest.raises(ValidationError, match="must not be negative"):
        set_profile(
            memory_store,
            kiln_id,
            element_interval_firings=10,
            actor=ACTOR,
            baseline_firings=-1,
        )
    with pytest.raises(ValidationError, match="not a kiln"):
        set_profile(memory_store, wheel.id, element_interval_firings=10, actor=ACTOR)
    with pytest.raises(ValidationError, match="service kind"):
        record_service(memory_store, kiln_id, kind="paint", actor=ACTOR)
    with pytest.raises(ValidationError, match="not a kiln"):
        record_service(memory_store, wheel.id, kind="inspection", actor=ACTOR)
    record = record_service(
        memory_store, kiln_id, kind="inspection", actor=ACTOR, notes="looks fine"
    )
    assert record.to_dict()["resets_elements"] is False
    assert list_service_records(memory_store, kiln_id)[0].id == record.id
    profile = set_profile(
        memory_store,
        kiln_id,
        element_interval_firings=10,
        actor=ACTOR,
        baseline_firings=3,
    )
    assert profile.to_dict()["baseline_firings"] == 3
    updated = set_profile(memory_store, kiln_id, element_interval_firings=12, actor=ACTOR)
    assert updated.baseline_firings == 3


def test_service_records_listed_newest_first(memory_store: Store) -> None:
    kiln_id, _program = seed_kiln(memory_store)
    set_profile(
        memory_store,
        kiln_id,
        element_interval_firings=50,
        actor=ACTOR,
        baseline_firings=0,
    )
    record_service(memory_store, kiln_id, kind="inspection", actor=ACTOR, notes="elements ok")
    record_service(memory_store, kiln_id, kind="element_change", actor=ACTOR, notes="new elements")
    records = list_service_records(memory_store, kiln_id)
    assert [record.kind for record in records] == ["element_change", "inspection"]
    assert records[0].notes == "new elements"
    assert kiln_health(memory_store, kiln_id).firings_since_service == 0
