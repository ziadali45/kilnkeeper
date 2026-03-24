from datetime import datetime, timedelta, timezone

import pytest

from kilnkeeper.allowance import (
    adjust_allowance,
    allowance_balance,
    allowance_events,
    consume_allowance,
    record_allowance_event,
    release_allowance,
)
from kilnkeeper.billing import list_charges, member_balance_cents
from kilnkeeper.errors import (
    ConflictError,
    InsufficientAllowanceError,
    NotFoundError,
    ValidationError,
)
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.membership_plans import create_plan, retire_plan
from kilnkeeper.memberships import (
    applicable_period,
    list_periods,
    membership_status,
    period_at,
    renew_period,
    sell_period,
)
from kilnkeeper.statements import member_statement
from kilnkeeper.store import Store

ACTOR = "front-desk"
UTC = timezone.utc
START = datetime(2027, 3, 1, 9, tzinfo=UTC)


@pytest.fixture()
def studio(memory_store: Store) -> dict[str, int]:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    plan = create_plan(
        memory_store,
        name="Monthly Maker",
        price_cents=9000,
        period_days=30,
        included_wheel_minutes=600,
        included_firing_units=10,
        max_freeze_days=14,
        grace_days=7,
        actor=ACTOR,
    )
    return {"member": member.id, "plan": plan.id}


def test_sell_period_grants_allowance_and_charges_fee(
    memory_store: Store, studio: dict[str, int]
) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    assert period.window.start == START
    assert period.window.end == START + timedelta(days=30)
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 600
    assert allowance_balance(memory_store, period.id, "firing_units") == 10
    assert [event.kind for event in allowance_events(memory_store, period.id)] == [
        "grant",
        "grant",
    ]
    charges = list_charges(memory_store, member_id=studio["member"])
    assert [(c.kind, c.amount_cents) for c in charges] == [("membership", 9000)]
    assert member_balance_cents(memory_store, studio["member"]) == 9000
    statement = member_statement(memory_store, studio["member"])
    assert statement[-1].running_balance_cents == 9000


def test_sell_snapshots_plan_terms(memory_store: Store, studio: dict[str, int]) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    retire_plan(memory_store, studio["plan"], actor=ACTOR)
    assert period.price_cents == 9000
    assert period.included_wheel_minutes == 600
    with pytest.raises(ConflictError):
        sell_period(
            memory_store,
            member_id=studio["member"],
            plan_id=studio["plan"],
            actor=ACTOR,
            starts_at=START + timedelta(days=40),
        )


def test_overlapping_period_refused_touching_allowed(
    memory_store: Store, studio: dict[str, int]
) -> None:
    first = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    with pytest.raises(ConflictError) as caught:
        sell_period(
            memory_store,
            member_id=studio["member"],
            plan_id=studio["plan"],
            actor=ACTOR,
            starts_at=START + timedelta(days=29),
        )
    assert caught.value.details["period_id"] == first.id
    renewed = renew_period(memory_store, member_id=studio["member"], actor=ACTOR)
    assert renewed.window.start == first.window.end
    assert allowance_balance(memory_store, renewed.id, "wheel_minutes") == 600


def test_renew_without_period_conflicts(memory_store: Store, studio: dict[str, int]) -> None:
    with pytest.raises(ConflictError):
        renew_period(memory_store, member_id=studio["member"], actor=ACTOR)


def test_left_member_cannot_buy_paused_can(memory_store: Store, studio: dict[str, int]) -> None:
    set_member_status(memory_store, studio["member"], "paused", actor=ACTOR)
    sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    other = create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    set_member_status(memory_store, other.id, "left", actor=ACTOR)
    with pytest.raises(ConflictError):
        sell_period(
            memory_store, member_id=other.id, plan_id=studio["plan"], actor=ACTOR, starts_at=START
        )


def test_zero_price_plan_raises_no_charge(memory_store: Store, studio: dict[str, int]) -> None:
    comped = create_plan(
        memory_store,
        name="Comped",
        price_cents=0,
        period_days=30,
        included_wheel_minutes=60,
        actor=ACTOR,
    )
    period = sell_period(
        memory_store, member_id=studio["member"], plan_id=comped.id, actor=ACTOR, starts_at=START
    )
    assert list_charges(memory_store, member_id=studio["member"]) == []
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 60
    assert allowance_balance(memory_store, period.id, "firing_units") == 0


def test_consume_and_release_are_idempotent_per_source(
    memory_store: Store, studio: dict[str, int]
) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    event = consume_allowance(
        memory_store,
        period_id=period.id,
        allowance="wheel_minutes",
        amount=120,
        source_type="booking",
        source_id=42,
        actor=ACTOR,
    )
    again = consume_allowance(
        memory_store,
        period_id=period.id,
        allowance="wheel_minutes",
        amount=120,
        source_type="booking",
        source_id=42,
        actor=ACTOR,
    )
    assert again.id == event.id
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 480
    with pytest.raises(ConflictError):
        consume_allowance(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            amount=60,
            source_type="booking",
            source_id=42,
            actor=ACTOR,
        )
    released = release_allowance(
        memory_store, allowance="wheel_minutes", source_type="booking", source_id=42, actor=ACTOR
    )
    assert released is not None and released.amount == 120
    released_again = release_allowance(
        memory_store, allowance="wheel_minutes", source_type="booking", source_id=42, actor=ACTOR
    )
    assert released_again is not None and released_again.id == released.id
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 600
    assert (
        release_allowance(
            memory_store,
            allowance="wheel_minutes",
            source_type="booking",
            source_id=99,
            actor=ACTOR,
        )
        is None
    )
    with pytest.raises(ValidationError):
        allowance_balance(memory_store, period.id, "table_minutes")


def test_applicable_period_half_open_boundaries(
    memory_store: Store, studio: dict[str, int]
) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    assert applicable_period(memory_store, studio["member"], START) is not None
    assert applicable_period(memory_store, studio["member"], START - timedelta(seconds=1)) is None
    end = START + timedelta(days=30)
    assert applicable_period(memory_store, studio["member"], end - timedelta(seconds=1))
    # The plan sold 7 grace days: coverage continues past the term end,
    # half-open at the grace end.
    assert period.grace_days == 7
    assert applicable_period(memory_store, studio["member"], end) is not None
    grace_end = end + timedelta(days=7)
    assert applicable_period(memory_store, studio["member"], grace_end - timedelta(seconds=1))
    assert applicable_period(memory_store, studio["member"], grace_end) is None
    assert period_at(memory_store, studio["member"], START).id == period.id  # type: ignore[union-attr]


def test_membership_status_and_expiring_list(memory_store: Store, studio: dict[str, int]) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    consume_allowance(
        memory_store,
        period_id=period.id,
        allowance="wheel_minutes",
        amount=90,
        source_type="booking",
        source_id=7,
        actor=ACTOR,
    )
    status = membership_status(memory_store, studio["member"], at=START + timedelta(days=10))
    assert status["frozen"] is False
    assert status["days_left"] == 20
    remaining = status["remaining"]
    assert isinstance(remaining, dict)
    assert remaining == {"wheel_minutes": 510, "firing_units": 10}

    in_grace = membership_status(memory_store, studio["member"], at=START + timedelta(days=31))
    assert in_grace["in_grace"] is True
    assert in_grace["days_left"] == 6
    assert in_grace["remaining"] == {"wheel_minutes": 510, "firing_units": 10}

    expired = membership_status(memory_store, studio["member"], at=START + timedelta(days=38))
    assert expired["period"] is None
    assert expired["in_grace"] is False
    assert expired["days_left"] == 0

    expiring = list_periods(memory_store, expiring_within_days=7, at=START + timedelta(days=24))
    assert [p.id for p in expiring] == [period.id]
    assert list_periods(memory_store, expiring_within_days=7, at=START) == []
    assert [p.id for p in list_periods(memory_store, member_id=studio["member"])] == [period.id]
    with pytest.raises(ValidationError):
        list_periods(memory_store, status="paused")


def test_allowance_balance_unknown_period_errors(memory_store: Store) -> None:
    with pytest.raises(NotFoundError):
        allowance_balance(memory_store, 999, "wheel_minutes")


def test_allowance_event_kind_and_sign_validated(
    memory_store: Store, studio: dict[str, int]
) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    with pytest.raises(ValidationError):
        record_allowance_event(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            kind="gift",
            amount=10,
            actor=ACTOR,
        )
    with pytest.raises(ValidationError):
        record_allowance_event(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            kind="grant",
            amount=-10,
            actor=ACTOR,
        )
    with pytest.raises(ValidationError):
        record_allowance_event(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            kind="consume",
            amount=10,
            actor=ACTOR,
        )


def test_allowance_consume_and_adjust_bounds(memory_store: Store, studio: dict[str, int]) -> None:
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    with pytest.raises(InsufficientAllowanceError):
        consume_allowance(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            amount=601,
            source_type="booking",
            source_id=1,
            actor=ACTOR,
        )
    with pytest.raises(ValidationError):
        adjust_allowance(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            amount=100_000,
            actor=ACTOR,
            note="generous",
        )
    with pytest.raises(ValidationError):
        adjust_allowance(
            memory_store,
            period_id=period.id,
            allowance="wheel_minutes",
            amount=-601,
            actor=ACTOR,
            note="claw back",
        )
    adjust_allowance(
        memory_store,
        period_id=period.id,
        allowance="wheel_minutes",
        amount=-600,
        actor=ACTOR,
        note="used off-system",
    )
    assert allowance_balance(memory_store, period.id, "wheel_minutes") == 0


def test_release_redirects_from_ended_period(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.timewin import now_utc

    now = now_utc()
    old = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=now - timedelta(days=60),
    )
    consume_allowance(
        memory_store,
        period_id=old.id,
        allowance="wheel_minutes",
        amount=120,
        source_type="booking",
        source_id=42,
        actor=ACTOR,
    )
    current = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=now - timedelta(days=1),
    )
    event = release_allowance(
        memory_store,
        allowance="wheel_minutes",
        source_type="booking",
        source_id=42,
        actor=ACTOR,
    )
    assert event is not None
    assert event.period_id == current.id
    assert allowance_balance(memory_store, current.id, "wheel_minutes") == 720
    assert allowance_balance(memory_store, old.id, "wheel_minutes") == 480


def test_membership_promo_and_gift_tender(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.promos import create_rule

    create_rule(
        memory_store, name="Join", actor=ACTOR, code="JOIN10", percent=10, scope="membership"
    )
    issued = issue_gift_card(memory_store, amount_cents=8100, actor=ACTOR)
    assert issued.code is not None
    period = sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
        promo_codes=["JOIN10"],
        gift_card=issued.code,
    )
    assert period.list_price_cents == 9000
    assert period.promo_discount_cents == 900
    assert period.price_cents == 8100
    assert member_balance_cents(memory_store, studio["member"]) == 0


def test_void_membership_charge_refused(memory_store: Store, studio: dict[str, int]) -> None:
    from kilnkeeper.billing import void_charge

    sell_period(
        memory_store,
        member_id=studio["member"],
        plan_id=studio["plan"],
        actor=ACTOR,
        starts_at=START,
    )
    charge = list_charges(memory_store, member_id=studio["member"])[0]
    with pytest.raises(ConflictError, match="cancel the membership"):
        void_charge(memory_store, charge.id, actor=ACTOR, reason="free month")
    assert member_balance_cents(memory_store, studio["member"]) == 9000


def test_sell_period_backdate_cap(memory_store: Store, studio: dict[str, int]) -> None:
    from datetime import UTC, datetime

    with pytest.raises(ValidationError, match="90 days"):
        sell_period(
            memory_store,
            member_id=studio["member"],
            plan_id=studio["plan"],
            actor=ACTOR,
            starts_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
