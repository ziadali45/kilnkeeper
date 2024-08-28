import pytest

from kilnkeeper.courses import (
    create_course,
    get_course,
    list_courses,
    retire_course,
    update_course_terms,
)
from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.materials import create_material
from kilnkeeper.store import Store

ACTOR = "desk"


def test_course_create_with_included_clay(memory_store: Store) -> None:
    clay = create_material(memory_store, name="Stoneware", actor=ACTOR)
    course = create_course(
        memory_store,
        title="Intro to Wheel",
        actor=ACTOR,
        level="intro",
        session_count=6,
        session_minutes=150,
        capacity=8,
        fee_cents=24000,
        clay_grams_included=5000,
        clay_material_id=clay.id,
        firing_units_included=12,
    )
    assert course.status == "active"
    assert course.to_dict()["fee"] == "240.00"
    assert get_course(memory_store, course.id) == course


def test_course_validation(memory_store: Store) -> None:
    attempts = [
        lambda: create_course(memory_store, title=" ", actor=ACTOR),
        lambda: create_course(memory_store, title="X", actor=ACTOR, level="expert"),
        lambda: create_course(memory_store, title="X", actor=ACTOR, session_count=0),
        lambda: create_course(memory_store, title="X", actor=ACTOR, session_minutes=10),
        lambda: create_course(memory_store, title="X", actor=ACTOR, capacity=0),
        lambda: create_course(memory_store, title="X", actor=ACTOR, fee_cents=-1),
        lambda: create_course(memory_store, title="X", actor=ACTOR, clay_grams_included=100),
        lambda: create_course(memory_store, title="X", actor=ACTOR, firing_units_included=-1),
    ]
    for attempt in attempts:
        with pytest.raises(ValidationError):
            attempt()
    with pytest.raises(NotFoundError):
        create_course(memory_store, title="X", actor=ACTOR, clay_material_id=999)


def test_course_retire_update_and_listing(memory_store: Store) -> None:
    intro = create_course(memory_store, title="Intro", actor=ACTOR, level="intro", fee_cents=100)
    adv = create_course(memory_store, title="Advanced", actor=ACTOR, level="advanced")
    updated = update_course_terms(memory_store, intro.id, actor=ACTOR, fee_cents=200, capacity=6)
    assert (updated.fee_cents, updated.capacity, updated.title) == (200, 6, "Intro")
    with pytest.raises(ValidationError):
        update_course_terms(memory_store, intro.id, actor=ACTOR, capacity=0)
    retire_course(memory_store, adv.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        retire_course(memory_store, adv.id, actor=ACTOR)
    assert [c.id for c in list_courses(memory_store, status="active")] == [intro.id]
    assert [c.id for c in list_courses(memory_store, level="advanced")] == [adv.id]
