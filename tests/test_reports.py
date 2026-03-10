from datetime import datetime, timezone

import pytest

from kilnkeeper.billing import create_charge, record_payment, void_charge
from kilnkeeper.bookings import cancel_booking, complete_booking, create_booking
from kilnkeeper.errors import ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.reports.kilns import kilns_report
from kilnkeeper.reports.members import members_report
from kilnkeeper.reports.period import percent, resolve_period
from kilnkeeper.reports.pieces import pieces_report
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
    complete_booking(
        memory_store,
        no_show.id,
        actor=ACTOR,
        no_show=True,
        now=datetime(2027, 3, 1, 2, tzinfo=UTC),
    )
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


def _insert_piece(store: Store, member_id: int, state: str, since: str) -> int:
    cursor = store.execute(
        "INSERT INTO pieces (member_id, title, clay_body, weight_grams, shelf_units,"
        " state, shelf_resource_id, created_at, updated_at)"
        " VALUES (?, 'Piece', 'stoneware', 400, 1, ?, NULL, ?, ?)",
        (member_id, state, since, since),
    )
    piece_id = int(cursor.lastrowid or 0)
    store.execute(
        "INSERT INTO piece_events (piece_id, from_state, to_state, actor, note, created_at)"
        " VALUES (?, NULL, ?, 'desk', '', ?)",
        (piece_id, state, since),
    )
    return piece_id


def test_pieces_aging_buckets_and_stale(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    with memory_store.transaction():
        _insert_piece(memory_store, member.id, "ready", "2027-03-01T00:00:00Z")
        _insert_piece(memory_store, member.id, "thrown", "2027-01-10T00:00:00Z")
        _insert_piece(memory_store, member.id, "picked_up", "2026-12-01T00:00:00Z")
    payload = pieces_report(memory_store, as_of=datetime(2027, 3, 21, tzinfo=UTC), stale_days=14)
    by_state = {row["state"]: row for row in payload["by_state"]}  # type: ignore[attr-defined]
    assert by_state["ready"]["max_age_days"] == 20
    assert by_state["picked_up"]["count"] == 1
    buckets = {row["bucket"]: row["count"] for row in payload["buckets"]}  # type: ignore[attr-defined]
    assert buckets["15-30"] == 1
    assert buckets["61+"] == 1
    assert payload["stale_ready_total"] == 1
    assert payload["stale_ready"][0]["member_email"] == "ada@example.org"  # type: ignore[index]
    assert payload["long_working_total"] == 1


def test_kilns_fill_outcomes_fees(memory_store: Store) -> None:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    kiln = create_resource(
        memory_store, kind="kiln", name="Kiln 1", actor=ACTOR, capacity=10, max_temp_c=1300
    )
    with memory_store.transaction():
        program = memory_store.execute(
            "INSERT INTO firing_programs (name, kind, target_temp_c, ramp_c_per_hour,"
            " hold_minutes, cool_minutes, fee_per_unit_cents, created_at, updated_at)"
            " VALUES ('Bisque', 'bisque', 1000, 100, 10, 20, 100,"
            " '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')"
        )
        program_id = int(program.lastrowid or 0)
        load = memory_store.execute(
            "INSERT INTO kiln_loads (kiln_resource_id, program_id, starts_at, ends_at,"
            " state, created_by, created_at, updated_at) VALUES (?, ?,"
            " '2027-03-02T00:00:00Z', '2027-03-02T10:00:00Z', 'unloaded', 'desk',"
            " '2027-03-01T00:00:00Z', '2027-03-01T00:00:00Z')",
            (kiln.id, program_id),
        )
        load_id = int(load.lastrowid or 0)
        memory_store.execute(
            "INSERT INTO kiln_loads (kiln_resource_id, program_id, starts_at, ends_at,"
            " state, created_by, created_at, updated_at) VALUES (?, ?,"
            " '2027-03-03T00:00:00Z', '2027-03-03T10:00:00Z', 'cancelled', 'desk',"
            " '2027-03-01T00:00:00Z', '2027-03-01T00:00:00Z')",
            (kiln.id, program_id),
        )
        for units, fee, outcome in ((4, 400, "ok"), (3, 300, "cracked")):
            piece_id = _insert_piece(
                memory_store, member.id, "bisque_fired", "2027-03-01T00:00:00Z"
            )
            memory_store.execute(
                "INSERT INTO kiln_load_items (load_id, piece_id, shelf_units,"
                " fee_cents, outcome) VALUES (?, ?, ?, ?, ?)",
                (load_id, piece_id, units, fee, outcome),
            )
    payload = kilns_report(memory_store, resolve_period("2027-03-01", "2027-04-01"))
    row = payload["by_kiln"][0]  # type: ignore[index]
    assert row["loads_unloaded"] == 1
    assert row["loads_cancelled"] == 1
    assert row["fill_pct"] == 70.0
    assert row["fee_cents"] == 700
    assert row["outcomes"]["ok"]["pct"] == 50.0
    assert row["mean_scheduled_minutes"] == 600
    program_row = payload["by_program"][0]  # type: ignore[index]
    assert program_row["estimated_minutes"] == 618
    assert program_row["mean_overrun_minutes"] == -18


def test_members_activity_and_inactive(memory_store: Store) -> None:
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    create_member(memory_store, name="Grace", email="grace@example.org", actor=ACTOR)
    create_charge(
        memory_store,
        member_id=ada.id,
        kind="manual",
        amount_cents=900,
        description="clay",
        actor=ACTOR,
    )
    payload = members_report(
        memory_store,
        resolve_period("2020-01-01", "2100-01-01"),
        inactive_days=60,
        now=datetime.now(UTC),
    )
    assert payload["members_total"] == 2
    assert payload["members"][0]["email"] == "ada@example.org"  # type: ignore[index]
    assert payload["members"][0]["balance_cents"] == 900  # type: ignore[index]
    assert payload["inactive_total"] == 1
    assert payload["inactive"][0]["email"] == "grace@example.org"  # type: ignore[index]


def test_revenue_outstanding_separates_credit(memory_store: Store) -> None:
    ada = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    bob = create_member(memory_store, name="Bob", email="bob@example.org", actor=ACTOR)
    create_charge(
        memory_store,
        member_id=ada.id,
        kind="manual",
        amount_cents=3000,
        description="clay",
        actor=ACTOR,
    )
    record_payment(memory_store, member_id=bob.id, amount_cents=5000, actor=ACTOR, method="cash")
    payload = revenue_report(memory_store, resolve_period("2020-01-01", "2100-01-01"))
    outstanding = payload["outstanding"]
    assert outstanding["owing_cents"] == 3000  # type: ignore[index]
    assert outstanding["credit_cents"] == 5000  # type: ignore[index]
    assert outstanding["members_owing"] == 1  # type: ignore[index]


def test_revenue_excludes_on_account_gift_issuance(memory_store: Store) -> None:
    from kilnkeeper.gift_issue import issue_gift_card
    from kilnkeeper.members import create_member

    member = create_member(memory_store, name="Dee", email="dee@example.org", actor=ACTOR)
    issue_gift_card(
        memory_store,
        amount_cents=5000,
        actor=ACTOR,
        method="on_account",
        purchaser_member_id=member.id,
    )
    payload = revenue_report(memory_store, resolve_period("2020-01-01", "2100-01-01"))
    assert payload["charged"]["total_cents"] == 0  # type: ignore[index]
    assert payload["gift_issued_on_account"]["total_cents"] == 5000  # type: ignore[index]
