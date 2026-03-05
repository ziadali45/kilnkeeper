import pytest

from kilnkeeper.errors import StateTransitionError, ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.pieces import (
    create_piece,
    list_pieces,
    piece_history,
    state_counts,
    transition_piece,
)
from kilnkeeper.resources import create_resource
from kilnkeeper.store import Store

ACTOR = "kiln-tech"


@pytest.fixture()
def member_id(memory_store: Store) -> int:
    return create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR).id


def make_piece(store: Store, member_id: int) -> int:
    return create_piece(
        store,
        member_id=member_id,
        title="Speckled mug",
        clay_body="stoneware",
        weight_grams=420,
        actor=ACTOR,
    ).id


def test_full_lifecycle(memory_store: Store, member_id: int) -> None:
    piece_id = make_piece(memory_store, member_id)
    for state in (
        "drying",
        "trimmed",
        "bisque_queued",
        "bisque_fired",
        "glazing",
        "glaze_queued",
        "glaze_fired",
        "ready",
        "picked_up",
    ):
        piece = transition_piece(memory_store, piece_id, state, actor=ACTOR)
        assert piece.state == state
    assert piece.is_terminal
    history = piece_history(memory_store, piece_id)
    assert history[0].to_state == "thrown"
    assert len(history) == 10


def test_illegal_transition_reports_allowed(memory_store: Store, member_id: int) -> None:
    piece_id = make_piece(memory_store, member_id)
    with pytest.raises(StateTransitionError) as caught:
        transition_piece(memory_store, piece_id, "ready", actor=ACTOR)
    assert caught.value.details["allowed"] == ["drying", "cracked", "discarded"]
    with pytest.raises(ValidationError):
        transition_piece(memory_store, piece_id, "levitating", actor=ACTOR)


def test_cracked_then_discarded_is_terminal(memory_store: Store, member_id: int) -> None:
    piece_id = make_piece(memory_store, member_id)
    transition_piece(memory_store, piece_id, "cracked", actor=ACTOR, note="rim split")
    transition_piece(memory_store, piece_id, "discarded", actor=ACTOR)
    with pytest.raises(StateTransitionError):
        transition_piece(memory_store, piece_id, "drying", actor=ACTOR)


def test_piece_validation(memory_store: Store, member_id: int) -> None:
    with pytest.raises(ValidationError):
        create_piece(
            memory_store,
            member_id=member_id,
            title=" ",
            clay_body="stoneware",
            weight_grams=100,
            actor=ACTOR,
        )
    with pytest.raises(ValidationError):
        create_piece(
            memory_store,
            member_id=member_id,
            title="Mug",
            clay_body="stoneware",
            weight_grams=0,
            actor=ACTOR,
        )
    wheel = create_resource(memory_store, kind="wheel", name="Wheel 1", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_piece(
            memory_store,
            member_id=member_id,
            title="Mug",
            clay_body="stoneware",
            weight_grams=100,
            actor=ACTOR,
            shelf_resource_id=wheel.id,
        )


def test_list_and_counts(memory_store: Store, member_id: int) -> None:
    first = make_piece(memory_store, member_id)
    make_piece(memory_store, member_id)
    transition_piece(memory_store, first, "drying", actor=ACTOR)
    assert len(list_pieces(memory_store, member_id=member_id)) == 2
    assert len(list_pieces(memory_store, state="thrown")) == 1
    counts = state_counts(memory_store)
    assert counts["thrown"] == 1 and counts["drying"] == 1 and counts["ready"] == 0


def test_create_piece_left_member_and_caps(memory_store: Store, member_id: int) -> None:
    from kilnkeeper.errors import ConflictError
    from kilnkeeper.members import set_member_status

    with pytest.raises(ValidationError, match="weight_grams"):
        create_piece(
            memory_store,
            member_id=member_id,
            title="Big",
            clay_body="stoneware",
            weight_grams=10**9,
            actor=ACTOR,
        )
    with pytest.raises(ValidationError, match="shelf_units"):
        create_piece(
            memory_store,
            member_id=member_id,
            title="Big",
            clay_body="stoneware",
            weight_grams=100,
            shelf_units=10**6,
            actor=ACTOR,
        )
    set_member_status(memory_store, member_id, "left", actor=ACTOR)
    with pytest.raises(ConflictError, match="has left"):
        make_piece(memory_store, member_id)
