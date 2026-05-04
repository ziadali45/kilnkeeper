from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kilnkeeper.errors import ConflictError
from kilnkeeper.shift_coverage import uncovered_loads
from kilnkeeper.shifts import complete_shift, schedule_shift
from kilnkeeper.staff import add_staff, list_staff, set_staff_status
from kilnkeeper.store import Store
from kilnkeeper.timesheets import pay_shift, pay_timesheet, timesheet
from kilnkeeper.timewin import Window

ACTOR = "manager"
START = datetime(2027, 5, 1, 9, tzinfo=UTC)


def _tech(store: Store) -> int:
    return add_staff(store, name="Tess", role="technician", hourly_rate_cents=2000, actor=ACTOR).id


def test_staff_lifecycle_and_shift_overlap(memory_store: Store) -> None:
    staff_id = _tech(memory_store)
    assert [person.id for person in list_staff(memory_store, role="technician")] == [staff_id]
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(hours=4)),
        actor=ACTOR,
    )
    assert shift.hourly_rate_cents == 2000
    with pytest.raises(ConflictError, match="already has shift"):
        schedule_shift(
            memory_store,
            staff_id=staff_id,
            window=Window(START + timedelta(hours=2), START + timedelta(hours=6)),
            actor=ACTOR,
        )
    set_staff_status(memory_store, staff_id, "inactive", actor=ACTOR)
    with pytest.raises(ConflictError, match="inactive"):
        schedule_shift(
            memory_store,
            staff_id=staff_id,
            window=Window(START + timedelta(days=1), START + timedelta(days=1, hours=2)),
            actor=ACTOR,
        )


def test_timesheet_pay_once(memory_store: Store) -> None:
    staff_id = _tech(memory_store)
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(minutes=90)),
        actor=ACTOR,
    )
    complete_shift(memory_store, shift.id, actor=ACTOR, now=START + timedelta(hours=5))
    sheet = timesheet(memory_store, staff_id)
    assert sheet["earned_cents"] == 3000
    assert sheet["unpaid_cents"] == 3000
    payment = pay_shift(memory_store, shift.id, actor=ACTOR)
    assert payment.amount_cents == 3000
    with pytest.raises(ConflictError, match="already paid"):
        pay_shift(memory_store, shift.id, actor=ACTOR)
    assert pay_timesheet(memory_store, staff_id, actor=ACTOR) == []
    assert timesheet(memory_store, staff_id)["unpaid_cents"] == 0


def test_uncovered_kiln_load_gap(memory_store: Store) -> None:
    from kilnkeeper.programs import create_program
    from kilnkeeper.resources import create_resource
    from kilnkeeper.timewin import format_instant

    kiln = create_resource(
        memory_store, kind="kiln", name="Kiln 1", actor=ACTOR, capacity=10, max_temp_c=1300
    )
    program = create_program(
        memory_store,
        name="Bisque",
        kind="bisque",
        actor=ACTOR,
        target_temp_c=1000,
        ramp_c_per_hour=100,
    )
    memory_store.execute(
        "INSERT INTO kiln_loads (kiln_resource_id, program_id, starts_at, ends_at,"
        " state, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, 'planned', ?, ?, ?)",
        (
            kiln.id,
            program.id,
            format_instant(START),
            format_instant(START + timedelta(hours=10)),
            ACTOR,
            format_instant(START),
            format_instant(START),
        ),
    )
    gaps = uncovered_loads(memory_store, now=START - timedelta(days=1), days=7)
    assert len(gaps) == 1
    staff_id = _tech(memory_store)
    schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(hours=4)),
        actor=ACTOR,
    )
    # Four hours on a ten-hour firing is partial cover, not cover.
    gaps = uncovered_loads(memory_store, now=START - timedelta(days=1), days=7)
    assert len(gaps) == 1
    assert gaps[0]["covered_minutes"] == 240
    assert gaps[0]["uncovered_minutes"] == 360
    from kilnkeeper.staff import add_staff

    second = add_staff(
        memory_store, name="Sam", role="technician", hourly_rate_cents=2000, actor=ACTOR
    ).id
    schedule_shift(
        memory_store,
        staff_id=second,
        window=Window(START + timedelta(hours=4), START + timedelta(hours=10)),
        actor=ACTOR,
    )
    assert uncovered_loads(memory_store, now=START - timedelta(days=1), days=7) == []


def test_shift_payment_void_and_guards(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError
    from kilnkeeper.shifts import cancel_shift, no_show_shift
    from kilnkeeper.timesheets import void_shift_payment

    staff_id = _tech(memory_store)
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(hours=2)),
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="cannot be paid"):
        pay_shift(memory_store, shift.id, actor=ACTOR)
    complete_shift(memory_store, shift.id, actor=ACTOR, now=START + timedelta(hours=5))
    payment = pay_shift(memory_store, shift.id, actor=ACTOR)
    voided = void_shift_payment(memory_store, payment.id, actor=ACTOR, reason="wrong rate")
    assert voided.voided
    with pytest.raises(ConflictError, match="already voided"):
        void_shift_payment(memory_store, payment.id, actor=ACTOR, reason="again")
    with pytest.raises(ValidationError, match="reason"):
        void_shift_payment(memory_store, payment.id, actor=ACTOR, reason=" ")
    # Voiding frees the shift to be paid correctly.
    assert pay_timesheet(memory_store, staff_id, actor=ACTOR)[0].amount_cents == 4000
    other = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START + timedelta(days=1), START + timedelta(days=1, hours=2)),
        actor=ACTOR,
    )
    assert (
        no_show_shift(memory_store, other.id, actor=ACTOR, now=START + timedelta(days=2)).status
        == "no_show"
    )
    third = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START + timedelta(days=2), START + timedelta(days=2, hours=2)),
        actor=ACTOR,
    )
    assert cancel_shift(memory_store, third.id, actor=ACTOR).status == "cancelled"


def test_rota_materialises_week_idempotently(memory_store: Store) -> None:
    from datetime import date

    from kilnkeeper.rota import add_template, list_templates, materialise_week

    staff_id = _tech(memory_store)
    add_template(
        memory_store,
        staff_id=staff_id,
        weekday=1,
        start_minute=9 * 60,
        end_minute=13 * 60,
        actor=ACTOR,
    )
    add_template(
        memory_store,
        staff_id=staff_id,
        weekday=3,
        start_minute=9 * 60,
        end_minute=13 * 60,
        actor=ACTOR,
    )
    assert len(list_templates(memory_store, staff_id=staff_id)) == 2
    with pytest.raises(ConflictError, match="already covers"):
        add_template(
            memory_store,
            staff_id=staff_id,
            weekday=1,
            start_minute=10 * 60,
            end_minute=12 * 60,
            actor=ACTOR,
        )
    monday = date(2027, 5, 3)
    assert monday.weekday() == 0
    result = materialise_week(memory_store, week_start=monday, actor=ACTOR)
    assert result["created_count"] == 2
    again = materialise_week(memory_store, week_start=monday, actor=ACTOR)
    assert again["created_count"] == 0
    assert len(again["skipped"]) == 2  # type: ignore[arg-type]


def test_shift_swap_resnapshots_rate(memory_store: Store) -> None:
    from kilnkeeper.shifts import swap_shift
    from kilnkeeper.staff import add_staff

    tess = _tech(memory_store)
    sam = add_staff(
        memory_store, name="Sam", role="technician", hourly_rate_cents=1500, actor=ACTOR
    ).id
    dee = add_staff(memory_store, name="Dee", role="desk", hourly_rate_cents=1200, actor=ACTOR).id
    shift = schedule_shift(
        memory_store,
        staff_id=tess,
        window=Window(START, START + timedelta(hours=4)),
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="technician shift"):
        swap_shift(memory_store, shift.id, to_staff_id=dee, actor=ACTOR)
    swapped = swap_shift(memory_store, shift.id, to_staff_id=sam, actor=ACTOR)
    assert swapped.staff_id == sam
    assert swapped.hourly_rate_cents == 1500
    with pytest.raises(ConflictError, match="already belongs"):
        swap_shift(memory_store, shift.id, to_staff_id=sam, actor=ACTOR)


def test_unavailability_blocks_scheduling_and_rota(memory_store: Store) -> None:
    from datetime import date

    from kilnkeeper.rota import add_template, materialise_week
    from kilnkeeper.unavailability import (
        add_unavailability,
        cancel_unavailability,
        list_unavailability,
    )

    staff_id = _tech(memory_store)
    leave = add_unavailability(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(days=7)),
        actor=ACTOR,
        reason="holiday",
    )
    with pytest.raises(ConflictError, match="unavailable"):
        schedule_shift(
            memory_store,
            staff_id=staff_id,
            window=Window(START + timedelta(days=1), START + timedelta(days=1, hours=4)),
            actor=ACTOR,
        )
    add_template(
        memory_store,
        staff_id=staff_id,
        weekday=1,
        start_minute=9 * 60,
        end_minute=13 * 60,
        actor=ACTOR,
    )
    result = materialise_week(memory_store, week_start=date(2027, 5, 3), actor=ACTOR)
    assert result["created_count"] == 0
    assert len(result["skipped"]) == 1  # type: ignore[arg-type]
    cancel_unavailability(memory_store, leave.id, actor=ACTOR)
    assert list_unavailability(memory_store, staff_id=staff_id, status="active") == []
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START + timedelta(days=1), START + timedelta(days=1, hours=4)),
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="swap or cancel"):
        add_unavailability(
            memory_store,
            staff_id=staff_id,
            window=Window(START, START + timedelta(days=2)),
            actor=ACTOR,
        )
    assert shift.status == "scheduled"


def test_staff_and_rota_validation(memory_store: Store) -> None:
    from datetime import date

    from kilnkeeper.errors import NotFoundError, ValidationError
    from kilnkeeper.rota import (
        add_template,
        list_templates,
        materialise_week,
        materialise_weeks,
        set_template_status,
    )
    from kilnkeeper.staff import add_staff, list_staff, set_staff_status
    from kilnkeeper.unavailability import get_unavailability

    with pytest.raises(ValidationError, match="need a name"):
        add_staff(memory_store, name=" ", role="desk", hourly_rate_cents=100, actor=ACTOR)
    with pytest.raises(ValidationError, match="role must be"):
        add_staff(memory_store, name="X", role="boss", hourly_rate_cents=100, actor=ACTOR)
    with pytest.raises(ValidationError, match="hourly rate"):
        add_staff(memory_store, name="X", role="desk", hourly_rate_cents=-1, actor=ACTOR)
    staff_id = _tech(memory_store)
    with pytest.raises(ValidationError, match="status must be"):
        set_staff_status(memory_store, staff_id, "retired", actor=ACTOR)
    assert list_staff(memory_store, role="technician")[0].id == staff_id
    with pytest.raises(ValidationError, match="weekday"):
        add_template(
            memory_store, staff_id=staff_id, weekday=7, start_minute=60, end_minute=120, actor=ACTOR
        )
    with pytest.raises(ValidationError, match="within one day"):
        add_template(
            memory_store, staff_id=staff_id, weekday=1, start_minute=120, end_minute=60, actor=ACTOR
        )
    template = add_template(
        memory_store,
        staff_id=staff_id,
        weekday=2,
        start_minute=9 * 60,
        end_minute=13 * 60,
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="already covers"):
        add_template(
            memory_store,
            staff_id=staff_id,
            weekday=2,
            start_minute=10 * 60,
            end_minute=14 * 60,
            actor=ACTOR,
        )
    set_template_status(memory_store, template.id, "inactive", actor=ACTOR)
    assert list_templates(memory_store, staff_id=staff_id, status="active") == []
    with pytest.raises(ValidationError, match="status must be"):
        set_template_status(memory_store, template.id, "gone", actor=ACTOR)
    with pytest.raises(ValidationError, match="Monday"):
        materialise_week(memory_store, week_start=date(2027, 5, 4), actor=ACTOR)
    with pytest.raises(ValidationError, match="weeks"):
        materialise_weeks(memory_store, week_start=date(2027, 5, 3), weeks=0, actor=ACTOR)
    with pytest.raises(NotFoundError):
        get_unavailability(memory_store, 999)


def test_future_shift_cannot_complete_or_no_show(memory_store: Store) -> None:
    from kilnkeeper.shifts import cancel_shift, no_show_shift

    staff_id = _tech(memory_store)
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(hours=4)),
        actor=ACTOR,
    )
    before = START - timedelta(hours=1)
    with pytest.raises(ConflictError, match="not started"):
        complete_shift(memory_store, shift.id, actor=ACTOR, now=before)
    with pytest.raises(ConflictError, match="not started"):
        no_show_shift(memory_store, shift.id, actor=ACTOR, now=before)
    # Cancelling ahead of time stays legitimate.
    assert cancel_shift(memory_store, shift.id, actor=ACTOR).status == "cancelled"


def test_timesheet_pages_past_one_thousand_shifts(memory_store: Store) -> None:
    from kilnkeeper.timewin import format_instant

    staff_id = _tech(memory_store)
    stamp = format_instant(START)
    for day in range(1001):
        start = START + timedelta(days=day)
        memory_store.execute(
            "INSERT INTO staff_shifts (staff_id, role, starts_at, ends_at, status,"
            " hourly_rate_cents, notes, created_by, created_at, updated_at)"
            " VALUES (?, 'technician', ?, ?, 'completed', 6000, '', ?, ?, ?)",
            (
                staff_id,
                format_instant(start),
                format_instant(start + timedelta(hours=1)),
                ACTOR,
                stamp,
                stamp,
            ),
        )
    sheet = timesheet(memory_store, staff_id)
    assert len(sheet["shifts"]) == 1001  # type: ignore[arg-type]
    assert sheet["unpaid_cents"] == 1001 * 6000
    assert len(pay_timesheet(memory_store, staff_id, actor=ACTOR)) == 1001


def test_rota_reactivation_rechecks_overlap(memory_store: Store) -> None:
    from kilnkeeper.rota import add_template, set_template_status

    staff_id = _tech(memory_store)
    first = add_template(
        memory_store, staff_id=staff_id, weekday=1, start_minute=540, end_minute=780, actor=ACTOR
    )
    set_template_status(memory_store, first.id, "inactive", actor=ACTOR)
    add_template(
        memory_store, staff_id=staff_id, weekday=1, start_minute=600, end_minute=840, actor=ACTOR
    )
    with pytest.raises(ConflictError, match="already covers"):
        set_template_status(memory_store, first.id, "active", actor=ACTOR)


def test_sub_minute_shift_refused(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError

    staff_id = _tech(memory_store)
    with pytest.raises(ValidationError, match="at least one minute"):
        schedule_shift(
            memory_store,
            staff_id=staff_id,
            window=Window(START, START + timedelta(seconds=59)),
            actor=ACTOR,
        )
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(seconds=60)),
        actor=ACTOR,
    )
    assert shift.pay_cents == 33


def test_complete_requires_shift_ended(memory_store: Store) -> None:
    staff_id = _tech(memory_store)
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(START, START + timedelta(hours=8)),
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="has not ended"):
        complete_shift(memory_store, shift.id, actor=ACTOR, now=START + timedelta(minutes=1))
    done = complete_shift(memory_store, shift.id, actor=ACTOR, now=START + timedelta(hours=8))
    assert done.status == "completed"


def test_deactivation_cancels_future_shifts(memory_store: Store) -> None:
    from datetime import UTC as _UTC

    staff_id = _tech(memory_store)
    future = datetime(2099, 5, 1, 9, tzinfo=_UTC)
    shift = schedule_shift(
        memory_store,
        staff_id=staff_id,
        window=Window(future, future + timedelta(hours=4)),
        actor=ACTOR,
    )
    set_staff_status(memory_store, staff_id, "inactive", actor=ACTOR)
    from kilnkeeper.shifts import get_shift

    assert get_shift(memory_store, shift.id).status == "cancelled"


def test_role_qualification_at_schedule_and_template(memory_store: Store) -> None:
    from kilnkeeper.rota import add_template

    desk_id = add_staff(
        memory_store, name="Dee", role="desk", hourly_rate_cents=1500, actor=ACTOR
    ).id
    with pytest.raises(ConflictError, match="qualification"):
        schedule_shift(
            memory_store,
            staff_id=desk_id,
            role="technician",
            window=Window(START, START + timedelta(hours=4)),
            actor=ACTOR,
        )
    with pytest.raises(ConflictError, match="qualification"):
        add_template(
            memory_store,
            staff_id=desk_id,
            weekday=0,
            start_minute=540,
            end_minute=780,
            role="technician",
            actor=ACTOR,
        )
    set_staff_status(memory_store, desk_id, "inactive", actor=ACTOR)
    with pytest.raises(ConflictError, match="inactive"):
        add_template(
            memory_store,
            staff_id=desk_id,
            weekday=0,
            start_minute=540,
            end_minute=780,
            actor=ACTOR,
        )


def test_staff_rate_and_shift_duration_caps(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError

    with pytest.raises(ValidationError, match="hourly rate"):
        add_staff(
            memory_store,
            name="Rich",
            role="desk",
            hourly_rate_cents=10**18,
            actor=ACTOR,
        )
    staff_id = _tech(memory_store)
    with pytest.raises(ValidationError, match="48 hours"):
        schedule_shift(
            memory_store,
            staff_id=staff_id,
            window=Window(START, START + timedelta(days=10)),
            actor=ACTOR,
        )


def test_materialise_unknown_staff_refused(memory_store: Store) -> None:
    from datetime import date

    from kilnkeeper.errors import NotFoundError, ValidationError
    from kilnkeeper.rota import materialise_week, materialise_weeks

    with pytest.raises(NotFoundError):
        materialise_week(memory_store, week_start=date(2027, 5, 3), actor=ACTOR, staff_id=999)
    with pytest.raises(ValidationError, match="calendar"):
        materialise_weeks(memory_store, week_start=date(9999, 12, 20), weeks=3, actor=ACTOR)


def test_unavailability_duplicate_and_inactive_refused(memory_store: Store) -> None:
    from kilnkeeper.unavailability import add_unavailability

    staff_id = _tech(memory_store)
    window = Window(START + timedelta(days=7), START + timedelta(days=9))
    add_unavailability(memory_store, staff_id=staff_id, window=window, actor=ACTOR)
    with pytest.raises(ConflictError, match="already unavailable"):
        add_unavailability(memory_store, staff_id=staff_id, window=window, actor=ACTOR)
    set_staff_status(memory_store, staff_id, "inactive", actor=ACTOR)
    with pytest.raises(ConflictError, match="inactive"):
        add_unavailability(
            memory_store,
            staff_id=staff_id,
            window=Window(START + timedelta(days=14), START + timedelta(days=15)),
            actor=ACTOR,
        )


def test_uncovered_loads_days_validation(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError

    with pytest.raises(ValidationError, match="days"):
        uncovered_loads(memory_store, days=0)
    with pytest.raises(ValidationError, match="days"):
        uncovered_loads(memory_store, days=10**9)


def test_swap_ended_shift_refused(memory_store: Store) -> None:
    from kilnkeeper.shifts import swap_shift

    tess = _tech(memory_store)
    sam = add_staff(
        memory_store, name="Sam", role="technician", hourly_rate_cents=1500, actor=ACTOR
    ).id
    shift = schedule_shift(
        memory_store,
        staff_id=tess,
        window=Window(START, START + timedelta(hours=4)),
        actor=ACTOR,
    )
    with pytest.raises(ConflictError, match="has ended"):
        swap_shift(
            memory_store,
            shift.id,
            to_staff_id=sam,
            actor=ACTOR,
            now=START + timedelta(hours=4),
        )


def test_staff_member_link_unique(memory_store: Store) -> None:
    from kilnkeeper.members import create_member
    from kilnkeeper.staff import link_staff_member

    member_id = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR).id
    first = add_staff(
        memory_store,
        name="Ada",
        role="desk",
        hourly_rate_cents=1500,
        actor=ACTOR,
        member_id=member_id,
    )
    with pytest.raises(ConflictError, match="already linked"):
        add_staff(
            memory_store,
            name="Ada2",
            role="desk",
            hourly_rate_cents=1500,
            actor=ACTOR,
            member_id=member_id,
        )
    second = add_staff(memory_store, name="Bo", role="desk", hourly_rate_cents=1500, actor=ACTOR)
    with pytest.raises(ConflictError, match="already linked"):
        link_staff_member(memory_store, second.id, member_id=member_id, actor=ACTOR)
    assert first.member_id == member_id


def test_timesheet_window_validation(memory_store: Store) -> None:
    from kilnkeeper.errors import ValidationError

    staff_id = _tech(memory_store)
    with pytest.raises(ValidationError, match="before its end"):
        timesheet(memory_store, staff_id, start=START, end=START)
