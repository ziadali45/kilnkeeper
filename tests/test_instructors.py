import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.instructors import (
    create_instructor,
    get_instructor,
    list_instructors,
    set_instructor_status,
)
from kilnkeeper.members import create_member
from kilnkeeper.store import Store

ACTOR = "desk"


def test_instructor_create_and_member_link(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    instructor = create_instructor(
        memory_store,
        name="  Ada   Potter ",
        email="ADA@Example.org",
        actor=ACTOR,
        member_id=member.id,
        hourly_pay_cents=4500,
    )
    assert instructor.name == "Ada Potter"
    assert instructor.email == "ada@example.org"
    assert instructor.status == "active"
    assert instructor.to_dict()["hourly_pay"] == "45.00"
    assert get_instructor(memory_store, instructor.id) == instructor


def test_instructor_validation(memory_store: Store) -> None:
    create_instructor(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    with pytest.raises(ConflictError):
        create_instructor(memory_store, name="Other", email="ada@example.org", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_instructor(memory_store, name=" ", email="x@example.org", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_instructor(memory_store, name="X", email="not-an-email", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_instructor(
            memory_store, name="X", email="x@example.org", actor=ACTOR, hourly_pay_cents=-1
        )
    with pytest.raises(NotFoundError):
        create_instructor(memory_store, name="X", email="x@example.org", actor=ACTOR, member_id=999)
    with pytest.raises(NotFoundError):
        get_instructor(memory_store, 999)


def test_instructor_status_and_listing(memory_store: Store) -> None:
    ada = create_instructor(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    bob = create_instructor(memory_store, name="Bob", email="bob@example.org", actor=ACTOR)
    set_instructor_status(memory_store, bob.id, "inactive", actor=ACTOR)
    with pytest.raises(ConflictError):
        set_instructor_status(memory_store, bob.id, "inactive", actor=ACTOR)
    with pytest.raises(ValidationError):
        set_instructor_status(memory_store, ada.id, "retired", actor=ACTOR)
    assert [i.id for i in list_instructors(memory_store)] == [ada.id, bob.id]
    assert [i.id for i in list_instructors(memory_store, status="inactive")] == [bob.id]
