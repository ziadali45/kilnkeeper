"""Enrolments: seats, fees, waitlist promotion and refunds.

A seat is not a scarce timed slot, so class waitlisting is deliberately
simpler than the resource waitlist: FIFO promotion on withdrawal,
charged at promotion, no offer-and-claim window. Fees are sourced
billing charges; refunds are ledger rows raising negative adjustment
charges, capped at the fee actually charged, split cent-exact across
sessions with :func:`kilnkeeper.money.split_cents`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.money import format_cents
from kilnkeeper.offerings import get_offering, list_sessions
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = ("enrolled", "waitlisted", "withdrawn", "completed")


@dataclass(frozen=True)
class Enrolment:
    id: int
    offering_id: int
    member_id: int
    status: str
    enrolled_at: str
    withdrawn_at: str | None
    fee_charged_cents: int
    refund_cents: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "offering_id": self.offering_id,
            "member_id": self.member_id,
            "status": self.status,
            "enrolled_at": self.enrolled_at,
            "withdrawn_at": self.withdrawn_at,
            "fee_charged_cents": self.fee_charged_cents,
            "fee_charged": format_cents(self.fee_charged_cents),
            "refund_cents": self.refund_cents,
        }


_SELECT = (
    "SELECT e.*, COALESCE(SUM(r.amount_cents), 0) AS refund_cents"
    " FROM enrolments e LEFT JOIN enrolment_refunds r ON r.enrolment_id = e.id"
)


def _from_row(row: sqlite3.Row) -> Enrolment:
    return Enrolment(
        id=int(row["id"]),
        offering_id=int(row["offering_id"]),
        member_id=int(row["member_id"]),
        status=str(row["status"]),
        enrolled_at=str(row["enrolled_at"]),
        withdrawn_at=row["withdrawn_at"],
        fee_charged_cents=int(row["fee_charged_cents"]),
        refund_cents=int(row["refund_cents"]),
    )


def get_enrolment(store: Store, enrolment_id: int) -> Enrolment:
    get_or_404(store, "enrolment", enrolment_id)
    row = store.one(f"{_SELECT} WHERE e.id = ? GROUP BY e.id", (enrolment_id,))
    assert row is not None  # existence checked above
    return _from_row(row)


def list_enrolments(
    store: Store,
    *,
    offering_id: int | None = None,
    member_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Enrolment]:
    builder = (
        ClauseBuilder()
        .eq("offering_id", offering_id)
        .eq("member_id", member_id)
        .choice("status", status, STATUSES)
    )
    page, page_params = page_clause(limit, offset)
    sql = f"{_SELECT}{builder.where()} GROUP BY e.id ORDER BY e.enrolled_at, e.id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]


def _check_member_free(store: Store, member_id: int, offering_id: int) -> None:
    """Enrolled sessions are hands-on: no clashing bookings or classes."""
    clash = store.one(
        "SELECT b.id AS booking_id, s.id AS session_id FROM class_sessions s"
        " JOIN bookings b ON b.member_id = ? AND b.status = 'confirmed'"
        " JOIN resources r ON r.id = b.resource_id"
        " WHERE s.offering_id = ? AND s.status = 'scheduled'"
        " AND r.kind IN ('wheel', 'table', 'room')"
        " AND b.starts_at < s.ends_at AND s.starts_at < b.ends_at"
        " ORDER BY s.starts_at LIMIT 1",
        (member_id, offering_id),
    )
    if clash is not None:
        raise ConflictError(
            "member already holds a hands-on booking overlapping a class session",
            details={
                "booking_id": int(clash["booking_id"]),
                "session_id": int(clash["session_id"]),
            },
        )
    other = store.one(
        "SELECT s2.id AS session_id FROM class_sessions s"
        " JOIN class_sessions s2 ON s2.offering_id != s.offering_id"
        " JOIN enrolments e ON e.offering_id = s2.offering_id"
        " WHERE s.offering_id = ? AND s.status = 'scheduled'"
        " AND s2.status = 'scheduled' AND e.member_id = ? AND e.status = 'enrolled'"
        " AND s.starts_at < s2.ends_at AND s2.starts_at < s.ends_at"
        " ORDER BY s2.starts_at LIMIT 1",
        (offering_id, member_id),
    )
    if other is not None:
        raise ConflictError(
            "member is already enrolled in a class overlapping these sessions",
            details={"session_id": int(other["session_id"])},
        )


def _charge_fee(store: Store, enrolment_id: int, *, actor: str) -> int:
    enrolment = get_enrolment(store, enrolment_id)
    offering = get_offering(store, enrolment.offering_id)
    if offering.fee_cents == 0:
        return 0
    charge = create_charge(
        store,
        member_id=enrolment.member_id,
        kind="class",
        amount_cents=offering.fee_cents,
        description=f"class fee: {offering.title}",
        actor=actor,
        source_type="enrolment",
        source_id=enrolment_id,
    )
    store.execute(
        "UPDATE enrolments SET fee_charged_cents = ? WHERE id = ?",
        (charge.amount_cents, enrolment_id),
    )
    return charge.amount_cents


def enrol(
    store: Store,
    *,
    offering_id: int,
    member_id: int,
    actor: str,
    waitlist: bool = False,
    now: datetime | None = None,
) -> Enrolment:
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        offering = get_offering(store, offering_id)
        if offering.status not in ("scheduled", "running"):
            raise ConflictError(f"offering {offering_id} is {offering.status}")
        member = get_member(store, member_id)
        if member.status == "left":
            raise ConflictError(f"member {member_id} has left the studio")
        sessions = list_sessions(store, offering_id)
        if sessions and all(session.window.end <= moment for session in sessions):
            raise ConflictError("offering has already finished")
        existing = store.one(
            "SELECT id, status FROM enrolments WHERE offering_id = ? AND member_id = ?",
            (offering_id, member_id),
        )
        if existing is not None and str(existing["status"]) != "withdrawn":
            raise ConflictError(
                f"member {member_id} is already {existing['status']} in this offering",
                details={"enrolment_id": int(existing["id"])},
            )
        enrolled_count = store.scalar(
            "SELECT COUNT(*) FROM enrolments WHERE offering_id = ? AND status = 'enrolled'",
            (offering_id,),
        )
        full = isinstance(enrolled_count, int) and enrolled_count >= offering.capacity
        if full and not waitlist:
            raise ConflictError(
                "offering is full",
                details={"capacity": offering.capacity, "enrolled": enrolled_count},
            )
        status = "waitlisted" if full else "enrolled"
        if status == "enrolled":
            _check_member_free(store, member_id, offering_id)
        stamp = format_instant(moment)
        if existing is not None:
            enrolment_id = int(existing["id"])
            store.execute(
                "UPDATE enrolments SET status = ?, enrolled_at = ?, withdrawn_at = NULL,"
                " fee_charged_cents = 0, created_by = ?, updated_at = ? WHERE id = ?",
                (status, stamp, actor, stamp, enrolment_id),
            )
        else:
            cursor = store.execute(
                "INSERT INTO enrolments (offering_id, member_id, status, enrolled_at,"
                " created_by, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (offering_id, member_id, status, stamp, actor, stamp),
            )
            enrolment_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="class.enrolled" if status == "enrolled" else "class.waitlisted",
            entity="enrolment",
            entity_id=enrolment_id,
            detail={"offering_id": offering_id, "member_id": member_id},
        )
        if status == "enrolled":
            _charge_fee(store, enrolment_id, actor=actor)
        return get_enrolment(store, enrolment_id)
