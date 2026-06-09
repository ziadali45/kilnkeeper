"""Storage overdue assessment: charge only the unassessed span."""

from __future__ import annotations

from datetime import date, timedelta

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.storage_assign import daily_overdue_cents
from kilnkeeper.storage_model import get_assignment, get_unit
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def assess_overdue(
    store: Store,
    assignment_id: int,
    *,
    through_on: date,
    actor: str,
    grace_days: int = 0,
) -> dict[str, object]:
    actor = require_actor(actor)
    if isinstance(grace_days, bool) or not isinstance(grace_days, int) or grace_days < 0:
        raise ValidationError("grace_days must be a non-negative whole number")
    with store.transaction():
        assignment = get_assignment(store, assignment_id)
        if assignment.status != "active":
            raise ConflictError(f"assignment {assignment_id} is {assignment.status}")
        ends = date.fromisoformat(assignment.ends_on)
        last = store.scalar(
            "SELECT MAX(through_on) FROM storage_overdue_assessments WHERE assignment_id = ?",
            (assignment_id,),
        )
        start = max(
            ends + timedelta(days=grace_days), date.fromisoformat(str(last)) if last else ends
        )
        days = (through_on - start).days
        if days <= 0:
            return {
                "assignment_id": assignment_id,
                "days": 0,
                "fee_cents": 0,
                "through_on": through_on.isoformat(),
                "assessed": False,
            }
        fee = days * daily_overdue_cents(assignment.monthly_fee_cents)
        if fee <= 0:
            return {
                "assignment_id": assignment_id,
                "days": days,
                "fee_cents": 0,
                "through_on": through_on.isoformat(),
                "assessed": False,
            }
        cursor = store.execute(
            "INSERT INTO storage_overdue_assessments (assignment_id, through_on,"
            " days, fee_cents, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (assignment_id, through_on.isoformat(), days, fee, actor, format_instant(now_utc())),
        )
        assessment_id = int(cursor.lastrowid or 0)
        unit = get_unit(store, assignment.unit_id)
        create_charge(
            store,
            member_id=assignment.member_id,
            kind="storage",
            amount_cents=fee,
            actor=actor,
            description=f"Storage {unit.code} overdue {days} day(s)",
            source_type="storage_overdue",
            source_id=assessment_id,
        )
        store.audit(
            actor=actor,
            action="storage.overdue_assessed",
            entity="storage_assignment",
            entity_id=assignment_id,
            detail={"days": days, "fee_cents": fee},
        )
        return {
            "assignment_id": assignment_id,
            "assessment_id": assessment_id,
            "days": days,
            "fee_cents": fee,
            "through_on": through_on.isoformat(),
            "assessed": True,
        }
