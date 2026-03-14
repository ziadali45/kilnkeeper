import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.members import (
    create_member,
    find_member_by_email,
    get_member,
    list_members,
    set_member_status,
    update_member_contact,
)
from kilnkeeper.store import Store

ACTOR = "front-desk"


def test_create_member_normalises_email_and_name(memory_store: Store) -> None:
    member = create_member(
        memory_store, name="  Ada   Lovelace ", email="ADA@Example.ORG", actor=ACTOR
    )
    assert member.name == "Ada Lovelace"
    assert member.email == "ada@example.org"
    assert member.status == "active"
    assert get_member(memory_store, member.id) == member
    assert find_member_by_email(memory_store, "ada@example.org") == member


def test_duplicate_email_is_conflict_with_existing_id(memory_store: Store) -> None:
    first = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    with pytest.raises(ConflictError) as caught:
        create_member(memory_store, name="Other Ada", email="ada@example.org", actor=ACTOR)
    assert caught.value.details["member_id"] == first.id


@pytest.mark.parametrize("email", ["nope", "a@b", "a b@c.org", "@x.org"])
def test_bad_email_refused(memory_store: Store, email: str) -> None:
    with pytest.raises(ValidationError):
        create_member(memory_store, name="Ada", email=email, actor=ACTOR)


def test_blank_actor_refused(memory_store: Store) -> None:
    with pytest.raises(ValidationError):
        create_member(memory_store, name="Ada", email="ada@example.org", actor="  ")


def test_status_changes_are_audited(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    paused = set_member_status(memory_store, member.id, "paused", actor=ACTOR)
    assert paused.status == "paused"
    assert set_member_status(memory_store, member.id, "paused", actor=ACTOR).status == "paused"
    rows = memory_store.all("SELECT action FROM audit_log ORDER BY id")
    actions = [row["action"] for row in rows]
    assert actions == ["member.created", "member.status_changed"]
    with pytest.raises(ValidationError):
        set_member_status(memory_store, member.id, "vanished", actor=ACTOR)


def test_update_contact_and_list_filters(memory_store: Store) -> None:
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    updated = update_member_contact(memory_store, ada.id, actor=ACTOR, phone="+1 555 0100")
    assert updated.phone == "+1 555 0100"
    assert updated.name == "Ada"
    with pytest.raises(ValidationError):
        update_member_contact(memory_store, ada.id, actor=ACTOR)
    assert [m.name for m in list_members(memory_store)] == ["Ada", "Grace"]
    assert [m.name for m in list_members(memory_store, search="grace@")] == ["Grace"]
    assert list_members(memory_store, search="%") == []
    set_member_status(memory_store, ada.id, "left", actor=ACTOR)
    assert [m.name for m in list_members(memory_store, status="active")] == ["Grace"]


def test_missing_member(memory_store: Store) -> None:
    with pytest.raises(NotFoundError):
        get_member(memory_store, 999)


def test_joined_on_sanity(memory_store: Store) -> None:
    from datetime import date

    with pytest.raises(ValidationError, match="future"):
        create_member(
            memory_store,
            name="Ada",
            email="ada@example.org",
            actor=ACTOR,
            joined_on=date(2999, 1, 1),
        )
    with pytest.raises(ValidationError, match="early"):
        create_member(
            memory_store,
            name="Ada",
            email="ada@example.org",
            actor=ACTOR,
            joined_on=date(1800, 1, 1),
        )
