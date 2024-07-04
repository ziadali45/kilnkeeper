from datetime import datetime, timezone

import pytest

from kilnkeeper.billing import create_charge, record_payment, void_charge
from kilnkeeper.bookings import cancel_booking, complete_booking, create_booking
from kilnkeeper.errors import ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.reports.period import percent, resolve_period
from kilnkeeper.reports.revenue import revenue_report
from kilnkeeper.reports.utilisation import utilisation_report
from kilnkeeper.resources import add_maintenance, create_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window

ACTOR = "desk"
UTC = timezone.utc


def test_period_parsing_and_percent() -> None:
    period = resolve_period("2027-03-01", "2027-04-01")
    assert period.minutes == 31 * 24 * 60
    assert period.to_dict() == {"from": "2027-03-01T00:00:00Z", "to": "2027-04-01T00:00:00Z"}
    with pytest.raises(ValidationError):
        resolve_period("2027-04-01", "2027-03-01")
    assert percent(1, 3) == 33.3
    assert percent(0, 10) == 0.0
    assert percent(5, 0) is None


def test_utilisation_clipping_no_show_buffer_maintenance(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    wheel = create_resource(
        memory_store,
        kind="wheel",
        name="Wheel 1",
        actor=ACTOR,
        setup_minutes=10,
        cleanup_minutes=10,
    )
    now = datetime(2027, 2, 1, tzinfo=UTC)
    create_booking(
        memory_store,
        member_id=member.id,
        resource_id=wheel.id,
        window=Window(datetime(2027, 2, 28, 23, tzinfo=UTC), datetime(2027, 3, 1, 1, tzinfo=UTC)),
        actor=ACTOR,
        now=now,
    )
    no_show = create_booking(
        memory_store,
        member_id=member.id,
        resource_id=wheel.id,
        window=Window(datetime(2027, 3, 1, 2, tzinfo=UTC), datetime(2027, 3, 1, 3, tzinfo=UTC)),
        actor=ACTOR,
        now=now,
    )
    complete_booking(memory_store, no_show.id, actor=ACTOR, no_show=True, now=now)
    cancelled = create_booking(
        memory_store,
        member_id=member.id,
        resource_id=wheel.id,
        window=Window(datetime(2027, 3, 1, 6, tzinfo=UTC), datetime(2027, 3, 1, 7, tzinfo=UTC)),
        actor=ACTOR,
        now=now,
    )
    cancel_booking(memory_store, cancelled.id, actor=ACTOR, now=now)
    add_maintenance(
        memory_store,
        wheel.id,
        Window(datetime(2027, 3, 1, 4, tzinfo=UTC), datetime(2027, 3, 1, 5, tzinfo=UTC)),
        reason="motor",
        actor=ACTOR,
    )
    payload = utilisation_report(memory_store, resolve_period("2027-03-01", "2027-03-02"))
    row = payload["resources"][0]  # type: ignore[index]
    assert row["booked_unit_minutes"] == 60
    assert row["no_show_unit_minutes"] == 60
    assert row["buffer_unit_minutes"] == 30
    assert row["maintenance_unit_minutes"] == 60
    assert row["available_unit_minutes"] == 1380
    assert row["utilisation_pct"] == 4.3
    assert payload["totals_by_kind"][0]["kind"] == "wheel"  # type: ignore[index]


def test_revenue_charged_collected_voided_outstanding(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    create_charge(
        memory_store,
        member_id=member.id,
        kind="manual",
        amount_cents=1000,
        description="clay",
        actor=ACTOR,
    )
    create_charge(
        memory_store,
        member_id=member.id,
        kind="adjustment",
        amount_cents=-200,
        description="goodwill",
        actor=ACTOR,
    )
    voided = create_charge(
        memory_store,
        member_id=member.id,
        kind="manual",
        amount_cents=500,
        description="mistake",
        actor=ACTOR,
    )
    void_charge(memory_store, voided.id, actor=ACTOR, reason="entered twice")
    record_payment(memory_store, member_id=member.id, amount_cents=700, actor=ACTOR, method="card")
    payload = revenue_report(memory_store, resolve_period("2020-01-01", "2100-01-01"))
    assert payload["charged"]["total_cents"] == 800  # type: ignore[index]
    assert payload["collected"]["total_cents"] == 700  # type: ignore[index]
    assert payload["collected"]["rows"][0]["method"] == "card"  # type: ignore[index]
    assert payload["voided"] == {  # type: ignore[comparison-overlap]
        "charges_count": 1,
        "charges_cents": 500,
        "payments_count": 0,
        "payments_cents": 0,
    }
    assert payload["outstanding"]["total_cents"] == 100  # type: ignore[index]
    assert payload["outstanding"]["members_owing"] == 1  # type: ignore[index]
    by_month = revenue_report(
        memory_store, resolve_period("2020-01-01", "2100-01-01"), group_by="month"
    )
    assert by_month["charged"]["rows"][0]["total"] == 800  # type: ignore[index]
