import pytest

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError
from kilnkeeper.membership_plans import create_plan, get_plan, list_plans, retire_plan
from kilnkeeper.store import Store

ACTOR = "front-desk"


def make_plan(store: Store, **overrides: object) -> object:
    kwargs: dict[str, object] = {
        "name": "Monthly Maker",
        "price_cents": 9000,
        "period_days": 30,
        "included_wheel_minutes": 600,
        "included_firing_units": 10,
        "max_freeze_days": 14,
        "grace_days": 7,
        "actor": ACTOR,
    }
    kwargs.update(overrides)
    return create_plan(store, **kwargs)  # type: ignore[arg-type]


def test_create_and_retire_plan(memory_store: Store) -> None:
    plan = make_plan(memory_store)
    assert plan.status == "active"  # type: ignore[attr-defined]
    assert plan.to_dict()["price"] == "90.00"  # type: ignore[attr-defined]
    retired = retire_plan(memory_store, plan.id, actor=ACTOR)  # type: ignore[attr-defined]
    assert retired.status == "retired"
    # Retiring twice is a no-op, not an error.
    assert retire_plan(memory_store, plan.id, actor=ACTOR).status == "retired"  # type: ignore[attr-defined]
    assert [p.id for p in list_plans(memory_store, status="retired")] == [plan.id]  # type: ignore[attr-defined]
    assert list_plans(memory_store, status="active") == []


def test_duplicate_plan_name_conflicts(memory_store: Store) -> None:
    first = make_plan(memory_store)
    with pytest.raises(ConflictError) as caught:
        make_plan(memory_store)
    assert caught.value.details["plan_id"] == first.id  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "  "},
        {"price_cents": -1},
        {"period_days": 0},
        {"period_days": 367},
        {"included_wheel_minutes": -1},
        {"included_firing_units": -1},
        {"max_freeze_days": 31},
        {"grace_days": 91},
    ],
)
def test_plan_validation(memory_store: Store, overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_plan(memory_store, **overrides)


def test_zero_price_plan_is_allowed(memory_store: Store) -> None:
    plan = make_plan(memory_store, name="Comped", price_cents=0)
    assert plan.price_cents == 0  # type: ignore[attr-defined]


def test_missing_plan(memory_store: Store) -> None:
    with pytest.raises(NotFoundError):
        get_plan(memory_store, 999)
    with pytest.raises(ValidationError):
        list_plans(memory_store, status="paused")
