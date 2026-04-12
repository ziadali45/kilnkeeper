import pytest

from kilnkeeper.errors import (
    ConflictError,
    EnvironmentError_,
    KilnkeeperError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
    require_actor,
)


def test_exit_status_contract() -> None:
    assert ValidationError("bad").exit_status == 2
    assert EnvironmentError_("no db").exit_status == 2
    assert ConflictError("overlap").exit_status == 1
    assert NotFoundError("gone").exit_status == 1
    assert StateTransitionError("nope").exit_status == 1


def test_codes_are_stable_and_distinct() -> None:
    codes = {
        cls("x").code
        for cls in (
            ValidationError,
            EnvironmentError_,
            ConflictError,
            NotFoundError,
            StateTransitionError,
        )
    }
    assert len(codes) == 5


def test_to_dict_includes_details_only_when_present() -> None:
    assert KilnkeeperError("plain").to_dict() == {"code": "error", "message": "plain"}
    err = ConflictError("overlap", details={"booking_id": 7})
    assert err.to_dict()["details"] == {"booking_id": 7}


def test_require_actor_trims_and_rejects_blank() -> None:
    assert require_actor("  front-desk ") == "front-desk"
    with pytest.raises(ValidationError):
        require_actor("   ")
    with pytest.raises(ValidationError):
        require_actor("x" * 81)


def test_require_actor_rejects_non_string() -> None:
    with pytest.raises(ValidationError):
        require_actor(None)  # type: ignore[arg-type]
