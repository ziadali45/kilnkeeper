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
