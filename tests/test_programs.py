import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.programs import create_program, list_programs
from kilnkeeper.store import Store

ACTOR = "kiln-tech"


def test_create_program_and_estimate(memory_store: Store) -> None:
    program = create_program(
        memory_store,
        name="Cone 6 Glaze",
        kind="glaze",
        target_temp_c=1222,
        ramp_c_per_hour=150,
        hold_minutes=15,
        cool_minutes=240,
        fee_per_unit_cents=350,
        actor=ACTOR,
    )
    # Ramp: ceil((1222-20)*60/150) = 481 minutes, plus hold and cool.
    assert program.estimated_minutes == 481 + 15 + 240
    assert program.to_dict()["estimated_minutes"] == program.estimated_minutes


def test_program_validation(memory_store: Store) -> None:
    base = {
        "name": "Bisque 04",
        "kind": "bisque",
        "target_temp_c": 1060,
        "ramp_c_per_hour": 120,
        "actor": ACTOR,
    }
    create_program(memory_store, **base)  # type: ignore[arg-type]
    with pytest.raises(ConflictError):
        create_program(memory_store, **base)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        create_program(memory_store, **{**base, "name": "X", "kind": "raku"})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        create_program(memory_store, **{**base, "name": "Y", "target_temp_c": 2000})  # type: ignore[arg-type]
    assert [p.name for p in list_programs(memory_store, kind="bisque")] == ["Bisque 04"]
    assert list_programs(memory_store, kind="glaze") == []
