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

from kilnkeeper.billing import create_charge, find_source_charge, void_charge
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.money import format_cents, split_cents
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


def _charge_fee(store: Store, enrolment_id: int, *, actor: str, now: datetime | None = None) -> int:
    enrolment = get_enrolment(store, enrolment_id)
    offering = get_offering(store, enrolment.offering_id)
    if offering.fee_cents == 0:
        return 0
    moment = now or now_utc()
    regular = [
        session for session in list_sessions(store, enrolment.offering_id) if not session.is_makeup
    ]
    amount = offering.fee_cents
    if regular:
        shares = split_cents(offering.fee_cents, [1] * len(regular))
        amount = sum(
            share
            for share, session in zip(shares, regular, strict=True)
            if session.status == "scheduled" and session.window.end > moment
        )
    if amount == 0:
        return 0
    charge = create_charge(
        store,
        member_id=enrolment.member_id,
        kind="class",
        amount_cents=amount,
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
    gift_card: str | None = None,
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
            "SELECT id, status FROM enrolments WHERE offering_id = ? AND member_id = ?"
            " AND status != 'withdrawn'",
            (offering_id, member_id),
        )
        if existing is not None:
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
        # Always a new row: a withdrawn enrolment is history with its
        # own (possibly voided) fee charge, never resurrected.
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
            fee = _charge_fee(store, enrolment_id, actor=actor, now=moment)
            if gift_card is not None:
                if fee <= 0:
                    raise ValidationError("a free enrolment needs no gift card tender")
                from kilnkeeper.gift_redemption import redeem_to_member

                redeem_to_member(
                    store,
                    code=gift_card,
                    member_id=member_id,
                    amount_cents=fee,
                    actor=actor,
                    now=moment,
                )
        elif gift_card is not None:
            raise ValidationError("gift card tender applies when a seat is confirmed")
        return get_enrolment(store, enrolment_id)


def record_refund(
    store: Store,
    enrolment_id: int,
    *,
    amount_cents: int,
    reason: str,
    actor: str,
    session_id: int | None = None,
) -> int:
    """One refund ledger row + its negative adjustment charge, capped at fee."""
    actor = require_actor(actor)
    if amount_cents <= 0:
        raise ValidationError("refund amount must be greater than zero")
    if not reason.strip():
        raise ValidationError("a refund needs a reason")
    with store.transaction():
        enrolment = get_enrolment(store, enrolment_id)
        if session_id is not None:
            existing = store.one(
                "SELECT id, amount_cents FROM enrolment_refunds"
                " WHERE enrolment_id = ? AND session_id = ?",
                (enrolment_id, session_id),
            )
            if existing is not None:
                if int(existing["amount_cents"]) != amount_cents:
                    raise ConflictError(
                        "session refund already recorded with a different amount",
                        details={
                            "refund_id": int(existing["id"]),
                            "amount_cents": int(existing["amount_cents"]),
                        },
                    )
                return int(existing["id"])
        if enrolment.refund_cents + amount_cents > enrolment.fee_charged_cents:
            raise ConflictError(
                "refunds would exceed the fee charged",
                details={
                    "fee_charged_cents": enrolment.fee_charged_cents,
                    "already_refunded_cents": enrolment.refund_cents,
                },
            )
        cursor = store.execute(
            "INSERT INTO enrolment_refunds (enrolment_id, session_id, amount_cents,"
            " reason, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                enrolment_id,
                session_id,
                amount_cents,
                reason.strip(),
                actor,
                format_instant(now_utc()),
            ),
        )
        refund_id = int(cursor.lastrowid or 0)
        create_charge(
            store,
            member_id=enrolment.member_id,
            kind="adjustment",
            amount_cents=-amount_cents,
            description=f"class refund: {reason.strip()}",
            actor=actor,
            source_type="enrolment_refund",
            source_id=refund_id,
        )
        store.audit(
            actor=actor,
            action="class.refund_recorded",
            entity="enrolment",
            entity_id=enrolment_id,
            detail={"amount_cents": amount_cents, "session_id": session_id},
        )
        return refund_id


def _promote_next(
    store: Store, offering_id: int, *, actor: str, now: datetime | None = None
) -> Enrolment | None:
    """FIFO promotion of one waitlisted enrolment per freed seat.

    A waitlisted member whose diary now clashes with the sessions is
    skipped — they keep their queue place — instead of vetoing the
    withdrawal that freed the seat; the next member who can actually
    attend is promoted.
    """
    rows = store.all(
        "SELECT id FROM enrolments WHERE offering_id = ? AND status = 'waitlisted'"
        " ORDER BY enrolled_at, id",
        (offering_id,),
    )
    enrolment_id = 0
    candidate = None
    for row in rows:
        candidate = get_enrolment(store, int(row["id"]))
        try:
            _check_member_free(store, candidate.member_id, offering_id)
        except ConflictError:
            store.audit(
                actor=actor,
                action="class.promotion_skipped",
                entity="enrolment",
                entity_id=candidate.id,
                detail={"offering_id": offering_id, "member_id": candidate.member_id},
            )
            candidate = None
            continue
        enrolment_id = candidate.id
        break
    if candidate is None:
        return None
    store.execute(
        "UPDATE enrolments SET status = 'enrolled', updated_at = ? WHERE id = ?",
        (format_instant(now_utc()), enrolment_id),
    )
    store.audit(
        actor=actor,
        action="class.promoted",
        entity="enrolment",
        entity_id=enrolment_id,
        detail={"offering_id": offering_id, "member_id": candidate.member_id},
    )
    _charge_fee(store, enrolment_id, actor=actor, now=now)
    return get_enrolment(store, enrolment_id)


def withdraw(
    store: Store, enrolment_id: int, *, actor: str, now: datetime | None = None
) -> Enrolment:
    """Withdraw, refund by sessions remaining, promote the waitlist head.

    The studio keeps the shares of sessions that were actually held
    (started and not cancelled); every other share is refundable, net
    of refunds already recorded (a session-cancel refund is part of
    the same total, never paid twice). With nothing held and nothing
    refunded yet the fee charge is simply voided in full.
    """
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        enrolment = get_enrolment(store, enrolment_id)
        if enrolment.status not in ("enrolled", "waitlisted"):
            raise ConflictError(f"enrolment {enrolment_id} is {enrolment.status}")
        was_enrolled = enrolment.status == "enrolled"
        sessions = [
            session
            for session in list_sessions(store, enrolment.offering_id)
            if not session.is_makeup
        ]
        stamp = format_instant(moment)
        store.execute(
            "UPDATE enrolments SET status = 'withdrawn', withdrawn_at = ?, updated_at = ?"
            " WHERE id = ?",
            (stamp, stamp, enrolment_id),
        )
        store.audit(
            actor=actor,
            action="class.withdrawn",
            entity="enrolment",
            entity_id=enrolment_id,
            detail={"offering_id": enrolment.offering_id, "member_id": enrolment.member_id},
        )
        if was_enrolled and enrolment.fee_charged_cents > 0 and sessions:
            shares = split_cents(enrolment.fee_charged_cents, [1] * len(sessions))
            kept = sum(
                share
                for share, session in zip(shares, sessions, strict=True)
                if session.window.start <= moment and session.status != "cancelled"
            )
            refund = enrolment.fee_charged_cents - kept - enrolment.refund_cents
            if refund > 0 and kept == 0 and enrolment.refund_cents == 0:
                charge = find_source_charge(
                    store, source_type="enrolment", source_id=enrolment_id, kind="class"
                )
                if charge is not None and not charge.is_voided:
                    void_charge(store, charge.id, actor=actor, reason="enrolment withdrawn")
            elif refund > 0:
                record_refund(
                    store,
                    enrolment_id,
                    amount_cents=refund,
                    reason="enrolment withdrawn",
                    actor=actor,
                )
        if was_enrolled:
            _promote_next(store, enrolment.offering_id, actor=actor, now=moment)
        return get_enrolment(store, enrolment_id)
