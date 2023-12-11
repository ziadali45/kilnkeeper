"""Seeded property tests: invariants over many generated inputs.

Deterministic seeds keep failures reproducible. These cover the pure
arithmetic (money splits, time windows) and the allowance ledger,
where an example-based test can pass while an invariant quietly breaks
for some other input shape.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from kilnkeeper.allowance import allowance_balance, consume_allowance, release_allowance
from kilnkeeper.members import create_member, list_members
from kilnkeeper.membership_plans import create_plan
from kilnkeeper.memberships import sell_period
from kilnkeeper.money import format_cents, parse_cents, split_cents
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, free_gaps, merge_windows

ACTOR = "front-desk"
UTC = timezone.utc


def test_split_cents_invariants_over_random_inputs() -> None:
    rng = random.Random(20261227)
    for _ in range(500):
        total = rng.randint(-100_000, 100_000)
        weights = [rng.randint(0, 50) for _ in range(rng.randint(1, 8))]
        if sum(weights) == 0:
            weights[0] = 1
        shares = split_cents(total, weights)
        assert sum(shares) == total
        weight_sum = sum(weights)
        for share, weight in zip(shares, weights, strict=True):
            exact = Fraction(abs(total) * weight, weight_sum)
            assert abs(abs(share) - exact) < 1
            if weight == 0:
                assert share == 0


def test_money_round_trip_over_random_cents() -> None:
    rng = random.Random(42)
    for _ in range(500):
        cents = rng.randint(-10_000_000, 10_000_000)
        assert parse_cents(format_cents(cents)) == cents


def test_free_gaps_never_overlap_busy_windows() -> None:
    rng = random.Random(7)
    day = datetime(2027, 3, 2, tzinfo=UTC)
    for _ in range(200):
        busy = []
        for _ in range(rng.randint(0, 6)):
            start = day + timedelta(minutes=rng.randint(0, 1200))
            busy.append(Window(start, start + timedelta(minutes=rng.randint(15, 240))))
        within = Window(day, day + timedelta(days=1))
        gaps = free_gaps(busy, within, minimum=timedelta(minutes=30))
        merged = merge_windows(busy)
        for gap in gaps:
            assert gap.minutes >= 30
            assert within.contains_window(gap)
            for block in merged:
                assert not gap.overlaps(block)
        assert gaps == sorted(gaps)


def test_allowance_ledger_invariant_over_random_operations(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    plan = create_plan(
        memory_store,
        name="Maker",
        price_cents=0,
        period_days=30,
        included_wheel_minutes=1000,
        included_firing_units=0,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store,
        member_id=member.id,
        plan_id=plan.id,
        actor=ACTOR,
        starts_at=datetime(2027, 3, 1, 9, tzinfo=UTC),
    )
    rng = random.Random(99)
    expected = 1000
    live: dict[int, int] = {}
    next_source = 1
    for _ in range(200):
        if live and rng.random() < 0.4:
            source_id = rng.choice(sorted(live))
            release_allowance(
                memory_store,
                allowance="wheel_minutes",
                source_type="booking",
                source_id=source_id,
                actor=ACTOR,
            )
            expected += live.pop(source_id)
        else:
            amount = rng.randint(1, 120)
            if amount > expected:
                continue
            consume_allowance(
                memory_store,
                period_id=period.id,
                allowance="wheel_minutes",
                amount=amount,
                source_type="booking",
                source_id=next_source,
                actor=ACTOR,
            )
            live[next_source] = amount
            next_source += 1
            expected -= amount
        assert allowance_balance(memory_store, period.id, "wheel_minutes") == expected
        assert expected >= 0


def test_search_input_is_never_sql(memory_store: Store) -> None:
    create_member(memory_store, name="Ada O'Brien", email="ada@example.org", actor=ACTOR)
    create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    assert list_members(memory_store, search="' OR 1=1 --") == []
    assert list_members(memory_store, search="'; DROP TABLE members; --") == []
    assert [m.name for m in list_members(memory_store, search="O'Brien")] == ["Ada O'Brien"]
    assert len(list_members(memory_store)) == 2
