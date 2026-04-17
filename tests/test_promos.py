from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.promos import PromoTarget, create_rule, find_rule_by_code, set_rule_status
from kilnkeeper.store import Store

ACTOR = "desk"


def test_rule_validation_and_code_uniqueness(memory_store: Store) -> None:
    from kilnkeeper.shop_products import create_product

    product = create_product(memory_store, sku="MUG", name="Mug", price_cents=1000, actor=ACTOR)
    rule = create_rule(
        memory_store,
        name="Spring",
        actor=ACTOR,
        code=" spring10 ",
        percent=10,
        scope="shop",
        targets=[PromoTarget("product", product.id, None)],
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


def test_application_usage_limits_and_release(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.members import create_member
    from kilnkeeper.pricing import BasketLine, evaluate_promos
    from kilnkeeper.promo_applications import record_applications, release_applications

    now = datetime(2027, 1, 1, tzinfo=UTC)
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    rule = _rule(memory_store, usage_limit=1, per_member_limit=1)
    priced = evaluate_promos([rule], [BasketLine("a", "shop", 10000)], now=now)
    recorded = record_applications(
        memory_store,
        priced,
        source_type="shop_sale",
        source_id=1,
        member_id=ada.id,
        actor=ACTOR,
        now=now,
    )
    assert recorded[0].discount_cents == 1000
    replay = record_applications(
        memory_store,
        priced,
        source_type="shop_sale",
        source_id=1,
        member_id=ada.id,
        actor=ACTOR,
        now=now,
    )
    assert replay[0].id == recorded[0].id
    with pytest.raises(ConflictError):
        record_applications(
            memory_store,
            priced,
            source_type="shop_sale",
            source_id=2,
            member_id=ada.id,
            actor=ACTOR,
            now=now,
        )
    with pytest.raises(ConflictError):
        record_applications(
            memory_store,
            priced,
            source_type="shop_sale",
            source_id=3,
            member_id=None,
            actor=ACTOR,
            now=now,
        )
    assert (
        release_applications(
            memory_store, source_type="shop_sale", source_id=1, actor=ACTOR, reason="void"
        )
        == 1
    )
    again = record_applications(
        memory_store,
        priced,
        source_type="shop_sale",
        source_id=2,
        member_id=ada.id,
        actor=ACTOR,
        now=now,
    )
    assert again[0].discount_cents == 1000


def test_rule_validation_guards(memory_store: Store) -> None:
    from datetime import UTC, datetime

    bad: list[dict[str, object]] = [
        {"name": " ", "percent": 10},
        {"name": "X"},
        {"name": "X", "percent": 10, "amount_cents": 100},
        {"name": "X", "percent": 0},
        {"name": "X", "percent": 101},
        {"name": "X", "amount_cents": 0},
        {"name": "X", "percent": 10, "cap_cents": 0},
        {"name": "X", "percent": 10, "min_subtotal_cents": -1},
        {"name": "X", "percent": 10, "scope": "nope"},
        {"name": "X", "percent": 10, "discount_bearer": "nope"},
        {"name": "X", "percent": 10, "usage_limit": 0},
        {"name": "X", "percent": 10, "per_member_limit": 0},
        {
            "name": "X",
            "percent": 10,
            "starts_at": datetime(2027, 1, 2, tzinfo=UTC),
            "ends_at": datetime(2027, 1, 1, tzinfo=UTC),
        },
        {"name": "X", "percent": 10, "targets": [PromoTarget("nope", 1, None)]},
        {"name": "X", "percent": 10, "targets": [PromoTarget("product", None, None)]},
        {"name": "X", "percent": 10, "targets": [PromoTarget("product", 1, "k")]},
    ]
    for kwargs in bad:
        with pytest.raises(ValidationError):
            create_rule(memory_store, actor=ACTOR, **kwargs)  # type: ignore[arg-type]
    rule = create_rule(memory_store, name="Dup", actor=ACTOR, code="DUP", percent=10)
    with pytest.raises(ConflictError):
        create_rule(memory_store, name="Dup2", actor=ACTOR, code="dup", percent=5)
    with pytest.raises(ValidationError):
        set_rule_status(memory_store, rule.id, "nope", actor=ACTOR)
    assert set_rule_status(memory_store, rule.id, "paused", actor=ACTOR).status == "paused"
    assert set_rule_status(memory_store, rule.id, "active", actor=ACTOR).status == "active"
    assert set_rule_status(memory_store, rule.id, "retired", actor=ACTOR).status == "retired"
    with pytest.raises(ConflictError):
        set_rule_status(memory_store, rule.id, "active", actor=ACTOR)
    assert find_rule_by_code(memory_store, "missing") is None
    found = find_rule_by_code(memory_store, "DUP")
    assert found is not None and found.id == rule.id


def test_pricing_targets_consignment_window_and_manual(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.membership_plans import create_plan
    from kilnkeeper.pricing import BasketLine, evaluate_promos
    from kilnkeeper.shop_products import create_product

    now = datetime(2027, 1, 1, tzinfo=UTC)
    product = create_product(memory_store, sku="MUG", name="Mug", price_cents=1000, actor=ACTOR)
    plan = create_plan(memory_store, name="Basic", price_cents=3000, period_days=30, actor=ACTOR)
    targeted = _rule(
        memory_store,
        name="Targeted",
        targets=[
            PromoTarget("product", product.id, None),
            PromoTarget("plan", plan.id, None),
            PromoTarget("resource_kind", None, "wheel"),
        ],
    )
    lines = [
        BasketLine("p", "shop", 1000, product_id=product.id),
        BasketLine("x", "shop", 1000, product_id=product.id + 1),
        BasketLine("c", "shop", 1000, product_id=product.id, consignment=True),
    ]
    apps = evaluate_promos([targeted], lines, now=now)
    assert apps[0].base_cents == 1000  # consignment excluded by default
    plan_rule = _rule(
        memory_store, name="Plan", scope="membership", targets=[PromoTarget("plan", plan.id, None)]
    )
    apps = evaluate_promos(
        [plan_rule], [BasketLine("m", "membership", 2000, plan_id=plan.id)], now=now
    )
    assert apps[0].discount_cents == 200
    wheel_rule = _rule(
        memory_store,
        name="Wheel",
        scope="booking",
        targets=[PromoTarget("resource_kind", None, "wheel")],
    )
    apps = evaluate_promos(
        [wheel_rule], [BasketLine("w", "booking", 2000, resource_kind="wheel")], now=now
    )
    assert apps[0].discount_cents == 200
    ended = _rule(memory_store, name="Ended", ends_at=datetime(2026, 12, 31, tzinfo=UTC))
    assert evaluate_promos([ended], lines, now=now) == []
    plain = _rule(memory_store, name="Plain", combinable_with_manual=False)
    assert evaluate_promos([plain], lines, now=now, manual_discount_cents=100) == []


def test_promo_usage_limits(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.members import create_member
    from kilnkeeper.pricing import BasketLine, evaluate_promos
    from kilnkeeper.promo_applications import list_applications, record_applications

    now = datetime(2027, 1, 1, tzinfo=UTC)
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    lines = [BasketLine("a", "shop", 1000)]

    def record(rule: object, source_id: int, member_id: int | None) -> object:
        return record_applications(
            memory_store,
            evaluate_promos([rule], lines, now=now),  # type: ignore[list-item]
            source_type="shop_sale",
            source_id=source_id,
            member_id=member_id,
            actor=ACTOR,
            now=now,
        )

    limited = _rule(memory_store, name="Once", usage_limit=1, per_member_limit=1)
    recorded = record(limited, 1, member.id)
    assert recorded[0].to_dict()["discount_cents"] == 100  # type: ignore[index]
    assert list_applications(memory_store, source_type="shop_sale", source_id=1)
    cases = [
        (limited, 2, member.id, "usage limit"),
        (
            _rule(memory_store, name="First", first_purchase_only=True),
            3,
            member.id,
            "first purchase",
        ),
        (_rule(memory_store, name="Members", requires_membership=True), 4, member.id, "membership"),
        (_rule(memory_store, name="WalkIn", per_member_limit=2), 5, None, "walk-ins"),
    ]
    for rule, source_id, member_id, message in cases:
        with pytest.raises(ConflictError, match=message):
            record(rule, source_id, member_id)


def test_stacked_min_subtotal_judged_on_original_base(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.pricing import BasketLine, evaluate_promos

    now = datetime(2027, 1, 1, tzinfo=UTC)
    first = _rule(memory_store, name="Half", percent=50, stack_group="a", priority=1)
    second = _rule(
        memory_store,
        name="Ten over 8000",
        percent=10,
        stack_group="b",
        priority=2,
        min_subtotal_cents=8000,
    )
    lines = [BasketLine(key="x", scope="shop", amount_cents=10000)]
    applications = evaluate_promos([first, second], lines, now=now)
    # Remaining base after 50% is 5000 (< 8000 minimum), but the
    # original eligible base was 10000, so both rules apply.
    assert [app.discount_cents for app in applications] == [5000, 500]


def test_first_purchase_only_counts_real_purchases(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.billing import create_charge
    from kilnkeeper.members import create_member
    from kilnkeeper.pricing import BasketLine, evaluate_promos
    from kilnkeeper.promo_applications import record_applications

    now = datetime(2027, 1, 1, tzinfo=UTC)
    member = create_member(memory_store, name="Cy", email="cy@example.org", actor=ACTOR)
    # A prior purchase with no promo at all still ends "first".
    create_charge(
        memory_store,
        member_id=member.id,
        kind="manual",
        amount_cents=500,
        description="clay",
        actor=ACTOR,
    )
    rule = _rule(memory_store, name="Welcome", first_purchase_only=True)
    priced = evaluate_promos(
        [rule], [BasketLine(key="x", scope="shop", amount_cents=1000)], now=now
    )
    with pytest.raises(ConflictError, match="first purchase"):
        record_applications(
            memory_store,
            priced,
            source_type="shop_sale",
            source_id=99,
            member_id=member.id,
            actor=ACTOR,
            now=now,
        )


def test_coded_promo_reasons(memory_store: Store) -> None:
    from datetime import UTC, datetime

    from kilnkeeper.pricing import BasketLine, evaluate_promos, require_coded_applied

    now = datetime(2027, 1, 1, tzinfo=UTC)
    lines = [BasketLine(key="x", scope="shop", amount_cents=1000)]
    paused = _rule(memory_store, name="Paused", code="PAUSED", percent=10)
    from kilnkeeper.promos import set_rule_status

    set_rule_status(memory_store, paused.id, "paused", actor=ACTOR)
    from kilnkeeper.promos import get_rule

    with pytest.raises(ValidationError, match="paused"):
        require_coded_applied([get_rule(memory_store, paused.id)], [], lines, now=now)
    scoped = _rule(memory_store, name="Scoped", code="SCOPED", percent=10, scope="booking")
    with pytest.raises(ValidationError, match="does not apply"):
        require_coded_applied([scoped], [], lines, now=now)
    minimum = _rule(memory_store, name="Min", code="MIN", percent=10, min_subtotal_cents=5000)
    with pytest.raises(ValidationError, match="larger subtotal"):
        require_coded_applied([minimum], [], lines, now=now)
    manual = _rule(
        memory_store,
        name="Manual",
        code="MANUAL",
        percent=10,
        combinable_with_manual=False,
    )
    with pytest.raises(ValidationError, match="manual discount"):
        require_coded_applied([manual], [], lines, now=now, manual_discount_cents=100)
    applied = evaluate_promos([minimum], lines, now=now)
    assert applied == []


def test_promo_targets_must_exist(memory_store: Store) -> None:
    with pytest.raises(ValidationError, match="no shop product"):
        _rule(memory_store, name="Ghost", targets=[PromoTarget("product", 999, None)])
    with pytest.raises(ValidationError, match="no membership plan"):
        _rule(memory_store, name="GhostPlan", targets=[PromoTarget("plan", 999, None)])
    with pytest.raises(ValidationError, match="resource kind"):
        _rule(
            memory_store,
            name="Banana",
            targets=[PromoTarget("resource_kind", None, "banana")],
        )
    with pytest.raises(ValidationError, match="duplicate"):
        _rule(
            memory_store,
            name="Dup",
            targets=[
                PromoTarget("resource_kind", None, "wheel"),
                PromoTarget("resource_kind", None, "wheel"),
            ],
        )


def test_duplicate_promo_codes_refused() -> None:
    from kilnkeeper.promos import dedupe_promo_codes

    assert dedupe_promo_codes([" a10 ", "B10"]) == ["A10", "B10"]
    with pytest.raises(ValidationError, match="given twice"):
        dedupe_promo_codes(["A10", "B10", "a10"])
