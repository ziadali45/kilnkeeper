"""Storage assignment lifecycle: assign, renew, release, overdue."""

from __future__ import annotations

import calendar
from datetime import date

from kilnkeeper.billing import create_charge, find_source_charge, void_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.storage_model import (
    StorageAssignment,
    get_assignment,
    get_unit,
    live_assignment_for_unit,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def add_months(start: date, months: int) -> date:
    """Calendar months later, clamping the day to the target month."""
    if months < 0:
        raise ValidationError("months must not be negative")
    index = start.year * 12 + (start.month - 1) + months
    year, month_zero = divmod(index, 12)
    month = month_zero + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def check_months(months: int) -> int:
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValidationError("months must be a whole number")
    if not 1 <= months <= 24:
        raise ValidationError("months must be between 1 and 24")
    return months


def assign_unit(
    store: Store,
    unit_id: int,
    member_id: int,
    *,
    starts_on: date,
    months: int,
    actor: str,
    contents_note: str = "",
) -> StorageAssignment:
    actor = require_actor(actor)
    term = check_months(months)
    ends_on = add_months(starts_on, term)
    with store.transaction():
        unit = get_unit(store, unit_id)
        member = get_member(store, member_id)
        if member.status == "left":
            raise ConflictError(f"member {member_id} has left the studio")
        if unit.status != "active":
            raise ConflictError(f"storage unit {unit.code} is {unit.status}")
        live = live_assignment_for_unit(store, unit_id)
        if live is not None:
            raise ConflictError(
                f"storage unit {unit.code} is already assigned",
                details={"assignment_id": live.id, "member_id": live.member_id},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO storage_assignments (unit_id, member_id, starts_on,"
            " ends_on, monthly_fee_cents, deposit_cents, contents_note,"
            " created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                unit_id,
                member_id,
                starts_on.isoformat(),
                ends_on.isoformat(),
                unit.monthly_fee_cents,
                unit.deposit_cents,
                contents_note.strip(),
                actor,
                stamp,
                stamp,
            ),
        )
        assignment_id = int(cursor.lastrowid or 0)
        fee = unit.monthly_fee_cents * term
        if fee > 0:
            create_charge(
                store,
                member_id=member_id,
                kind="storage",
                amount_cents=fee,
                actor=actor,
                description=f"Storage {unit.code} for {term} month(s)",
                source_type="storage_assignment",
                source_id=assignment_id,
            )
        if unit.deposit_cents > 0:
            create_charge(
                store,
                member_id=member_id,
                kind="storage",
                amount_cents=unit.deposit_cents,
                actor=actor,
                description=f"Storage deposit {unit.code}",
                source_type="storage_deposit",
                source_id=assignment_id,
            )
        store.audit(
            actor=actor,
            action="storage.assigned",
            entity="storage_assignment",
            entity_id=assignment_id,
            detail={"unit_id": unit_id, "member_id": member_id, "months": term},
        )
        return get_assignment(store, assignment_id)


def renew_assignment(
    store: Store, assignment_id: int, *, months: int, actor: str
) -> StorageAssignment:
    """Extend an active assignment at its snapshotted monthly fee."""
    actor = require_actor(actor)
    term = check_months(months)
    with store.transaction():
        assignment = get_assignment(store, assignment_id)
        if assignment.status != "active":
            raise ConflictError(f"assignment {assignment_id} is {assignment.status}")
        previous = date.fromisoformat(assignment.ends_on)
        new_end = add_months(previous, term)
        fee = assignment.monthly_fee_cents * term
        cursor = store.execute(
            "INSERT INTO storage_renewals (assignment_id, months,"
            " previous_ends_on, new_ends_on, fee_cents, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                assignment_id,
                term,
                assignment.ends_on,
                new_end.isoformat(),
                fee,
                actor,
                format_instant(now_utc()),
            ),
        )
        renewal_id = int(cursor.lastrowid or 0)
        store.execute(
            "UPDATE storage_assignments SET ends_on = ?, updated_at = ? WHERE id = ?",
            (new_end.isoformat(), format_instant(now_utc()), assignment_id),
        )
        if fee > 0:
            unit = get_unit(store, assignment.unit_id)
            create_charge(
                store,
                member_id=assignment.member_id,
                kind="storage",
                amount_cents=fee,
                actor=actor,
                description=f"Storage {unit.code} renewal {term} month(s)",
                source_type="storage_renewal",
                source_id=renewal_id,
            )
        store.audit(
            actor=actor,
            action="storage.renewed",
            entity="storage_assignment",
            entity_id=assignment_id,
            detail={"months": term, "new_ends_on": new_end.isoformat()},
        )
        return get_assignment(store, assignment_id)


def unused_whole_months(released_on: date, ends_on: date) -> int:
    """Whole calendar months still unused at release; part months are kept."""
    months = 0
    while add_months(released_on, months + 1) <= ends_on:
        months += 1
    return months


def _void_assignment_charges(store: Store, assignment_id: int, *, actor: str) -> None:
    for source_type in ("storage_assignment", "storage_deposit"):
        charge = find_source_charge(
            store, source_type=source_type, source_id=assignment_id, kind="storage"
        )
        if charge is not None and not charge.is_voided:
            void_charge(store, charge.id, actor=actor, reason="storage assignment cancelled")
    rows = store.all(
        "SELECT id FROM storage_renewals WHERE assignment_id = ? ORDER BY id",
        (assignment_id,),
    )
    for row in rows:
        charge = find_source_charge(
            store, source_type="storage_renewal", source_id=int(row["id"]), kind="storage"
        )
        if charge is not None and not charge.is_voided:
            void_charge(store, charge.id, actor=actor, reason="storage assignment cancelled")


def release_assignment(
    store: Store,
    assignment_id: int,
    *,
    released_on: date,
    actor: str,
    damage_fee_cents: int = 0,
    note: str = "",
) -> StorageAssignment:
    actor = require_actor(actor)
    if isinstance(damage_fee_cents, bool) or not isinstance(damage_fee_cents, int):
        raise ValidationError("damage_fee_cents must be an integer number of cents")
    if damage_fee_cents < 0:
        raise ValidationError("damage_fee_cents must not be negative")
    with store.transaction():
        assignment = get_assignment(store, assignment_id)
        if assignment.status != "active":
            raise ConflictError(f"assignment {assignment_id} is {assignment.status}")
        starts = date.fromisoformat(assignment.starts_on)
        ends = date.fromisoformat(assignment.ends_on)
        if released_on < starts and damage_fee_cents:
            raise ValidationError("a cancelled assignment cannot carry a damage fee")
        status = "cancelled" if released_on < starts else "released"
        store.execute(
            "UPDATE storage_assignments SET status = ?, released_on = ?,"
            " release_note = ?, damage_fee_cents = ?, updated_at = ? WHERE id = ?",
            (
                status,
                released_on.isoformat(),
                note.strip(),
                damage_fee_cents,
                format_instant(now_utc()),
                assignment_id,
            ),
        )
        if status == "cancelled":
            _void_assignment_charges(store, assignment_id, actor=actor)
        else:
            _settle_release(store, assignment, released_on, ends, damage_fee_cents, actor=actor)
        store.audit(
            actor=actor,
            action=f"storage.{status}",
            entity="storage_assignment",
            entity_id=assignment_id,
            detail={"released_on": released_on.isoformat(), "damage_fee_cents": damage_fee_cents},
        )
        return get_assignment(store, assignment_id)


def _settle_release(
    store: Store,
    assignment: StorageAssignment,
    released_on: date,
    ends_on: date,
    damage_fee_cents: int,
    *,
    actor: str,
) -> None:
    unit = get_unit(store, assignment.unit_id)
    unused_credit = unused_whole_months(released_on, ends_on) * assignment.monthly_fee_cents
    deposit_return = max(assignment.deposit_cents - damage_fee_cents, 0)
    credit = unused_credit + deposit_return
    if credit > 0:
        create_charge(
            store,
            member_id=assignment.member_id,
            kind="adjustment",
            amount_cents=-credit,
            actor=actor,
            description=f"Storage {unit.code} release credit",
            source_type="storage_release",
            source_id=assignment.id,
        )
    excess_damage = damage_fee_cents - assignment.deposit_cents
    if excess_damage > 0:
        create_charge(
            store,
            member_id=assignment.member_id,
            kind="storage",
            amount_cents=excess_damage,
            actor=actor,
            description=f"Storage {unit.code} damage beyond deposit",
            source_type="storage_release",
            source_id=assignment.id,
        )


def daily_overdue_cents(monthly_fee_cents: int) -> int:
    """Overdue day rate: a thirtieth of the month, rounded up to a cent."""
    return -(-monthly_fee_cents // 30)


def list_overdue(store: Store, *, as_of: date) -> list[dict[str, object]]:
    rows = store.all(
        "SELECT a.*, u.code AS unit_code,"
        " COALESCE(MAX(o.through_on), a.ends_on) AS assessed_through"
        " FROM storage_assignments a"
        " JOIN storage_units u ON u.id = a.unit_id"
        " LEFT JOIN storage_overdue_assessments o ON o.assignment_id = a.id"
        " WHERE a.status = 'active' AND a.ends_on < ?"
        " GROUP BY a.id ORDER BY a.ends_on, a.id",
        (as_of.isoformat(),),
    )
    overdue: list[dict[str, object]] = []
    for row in rows:
        ends = date.fromisoformat(str(row["ends_on"]))
        days = (as_of - ends).days
        assessed = date.fromisoformat(str(row["assessed_through"]))
        unassessed = max(0, (as_of - assessed).days)
        overdue.append(
            {
                "assignment_id": int(row["id"]),
                "unit_id": int(row["unit_id"]),
                "unit_code": str(row["unit_code"]),
                "member_id": int(row["member_id"]),
                "ends_on": str(row["ends_on"]),
                "days_overdue": days,
                "unassessed_days": unassessed,
                "daily_fee_cents": daily_overdue_cents(int(row["monthly_fee_cents"])),
            }
        )
    return overdue
