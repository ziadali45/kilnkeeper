from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.promos import PromoTarget, create_rule, find_rule_by_code, set_rule_status
from kilnkeeper.store import Store

ACTOR = "desk"


def test_rule_validation_and_code_uniqueness(memory_store: Store) -> None:
    rule = create_rule(
        memory_store,
        name="Spring",
        actor=ACTOR,
        code=" spring10 ",
        percent=10,
        scope="shop",
        targets=[PromoTarget("product", 3, None)],
    )
    assert rule.code == "SPRING10"
    assert find_rule_by_code(memory_store, "spring10") is not None
    with pytest.raises(ConflictError):
        create_rule(memory_store, name="Again", actor=ACTOR, code="SPRING10", percent=5)
    with pytest.raises(ValidationError):
        create_rule(memory_store, name="Both", actor=ACTOR, percent=5, amount_cents=100)
    with pytest.raises(ValidationError):
        create_rule(memory_store, name="Neither", actor=ACTOR)
    paused = set_rule_status(memory_store, rule.id, "paused", actor=ACTOR)
    assert paused.status == "paused"
    retired = set_rule_status(memory_store, rule.id, "retired", actor=ACTOR)
    assert retired.status == "retired"
    with pytest.raises(ConflictError):
        set_rule_status(memory_store, rule.id, "active", actor=ACTOR)


def _rule(memory_store: Store, **overrides: object):  # type: ignore[no-untyped-def]
    kwargs: dict[str, object] = {"name": "Rule", "actor": ACTOR, "percent": 10, "scope": "shop"}
    kwargs.update(overrides)
    return create_rule(memory_store, **kwargs)  # type: ignore[arg-type]


def test_pricing_percent_cap_min_and_allocation(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.pricing import BasketLine, evaluate_promos

    now = datetime(2027, 1, 1, tzinfo=UTC)
    capped = _rule(memory_store, percent=50, cap_cents=300)
    lines = [BasketLine("a", "shop", 1000), BasketLine("b", "shop", 500)]
    apps = evaluate_promos([capped], lines, now=now)
    assert len(apps) == 1 and apps[0].discount_cents == 300
    assert sum(share for _key, share in apps[0].line_shares) == 300
    minimum = _rule(memory_store, name="Min", percent=10, min_subtotal_cents=2000)
    assert evaluate_promos([minimum], lines, now=now) == []
    fixed = _rule(memory_store, name="Fixed", percent=None, amount_cents=99999)
    apps = evaluate_promos([fixed], lines, now=now)
    assert apps[0].discount_cents == 1500


def test_pricing_stacking_groups_and_exclusive(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.pricing import BasketLine, evaluate_promos

    now = datetime(2027, 1, 1, tzinfo=UTC)
    small = _rule(memory_store, name="Small", percent=10, stack_group="g")
    big = _rule(memory_store, name="Big", percent=20, stack_group="g")
    other = _rule(memory_store, name="Other", percent=10, stack_group="h")
    lines = [BasketLine("a", "shop", 10000)]
    apps = evaluate_promos([small, big, other], lines, now=now)
    assert [app.rule.name for app in apps] == ["Big", "Other"]
    assert sum(app.discount_cents for app in apps) == 2000 + 800
    exclusive = _rule(memory_store, name="Excl", percent=5, exclusive=True)
    apps = evaluate_promos([big, exclusive], lines, now=now)
    assert [app.rule.name for app in apps] == ["Excl"]
    consignment = [BasketLine("c", "shop", 10000, consignment=True)]
    assert evaluate_promos([big], consignment, now=now) == []
