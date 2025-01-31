"""Instructor pay: money out, recorded per completed session.

Pay is its own ledger, not a member charge. Recording pay for a session
is idempotent: a retry with the same amount returns the existing
payment, a different amount is a conflict. Cancelled sessions pay
nothing unless the operator explicitly records a late-cancellation
payment. Voiding requires a reason and never deletes.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.billing import PAYMENT_METHODS
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.instructors import get_instructor
from kilnkeeper.money import format_cents
from kilnkeeper.offerings import get_offering, get_session
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class InstructorPayment:
    id: int
    instructor_id: int
    session_id: int | None
    amount_cents: int
    method: str
    reference: str
    voided_at: str | None
    void_reason: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "instructor_id": self.instructor_id,
            "session_id": self.session_id,
            "amount_cents": self.amount_cents,
            "amount": format_cents(self.amount_cents),
            "method": self.method,
            "reference": self.reference,
            "voided_at": self.voided_at,
            "void_reason": self.void_reason,
        }


def _from_row(row: sqlite3.Row) -> InstructorPayment:
    return InstructorPayment(
        id=int(row["id"]),
        instructor_id=int(row["instructor_id"]),
        session_id=row["session_id"],
        amount_cents=int(row["amount_cents"]),
        method=str(row["method"]),
        reference=str(row["reference"]),
        voided_at=row["voided_at"],
        void_reason=row["void_reason"],
    )


def pay_instructor(
    store: Store,
    *,
    session_id: int,
    actor: str,
    amount_cents: int | None = None,
    method: str = "transfer",
    reference: str = "",
    pay_cancelled: bool = False,
) -> InstructorPayment:
    actor = require_actor(actor)
    if method not in PAYMENT_METHODS:
        raise ValidationError(f"method must be one of {PAYMENT_METHODS}, got {method!r}")
    with store.transaction():
        session = get_session(store, session_id)
        offering = get_offering(store, session.offering_id)
        amount = offering.instructor_pay_cents_per_session if amount_cents is None else amount_cents
        if amount <= 0:
            raise ValidationError("instructor payment must be greater than zero")
        existing = store.one(
            "SELECT * FROM instructor_payments WHERE session_id = ? AND voided_at IS NULL",
            (session_id,),
        )
        if existing is not None:
            if int(existing["amount_cents"]) != amount:
                raise ConflictError(
                    "session already paid a different amount",
                    details={
                        "payment_id": int(existing["id"]),
                        "amount_cents": int(existing["amount_cents"]),
                    },
                )
            return _from_row(existing)
        if amount != offering.instructor_pay_cents_per_session and not reference.strip():
            raise ValidationError(
                "paying a non-rate amount needs a reference explaining the difference",
                details={
                    "rate_cents": offering.instructor_pay_cents_per_session,
                    "amount_cents": amount,
                },
            )
        if session.status == "cancelled" and not pay_cancelled:
            raise ConflictError(
                "cancelled sessions pay nothing by default; pass pay_cancelled to record one"
            )
        if session.status == "scheduled":
            raise ConflictError("cannot pay for a session that has not happened yet")
        cursor = store.execute(
            "INSERT INTO instructor_payments (instructor_id, session_id, amount_cents,"
            " method, reference, paid_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                offering.instructor_id,
                session_id,
                amount,
                method,
                reference.strip(),
                actor,
                format_instant(now_utc()),
            ),
        )
        payment_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="instructor.paid",
            entity="instructor",
            entity_id=offering.instructor_id,
            detail={"session_id": session_id, "amount_cents": amount, "method": method},
        )
        row = store.one("SELECT * FROM instructor_payments WHERE id = ?", (payment_id,))
        assert row is not None
        return _from_row(row)


def void_instructor_payment(
    store: Store, payment_id: int, *, actor: str, reason: str
) -> InstructorPayment:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("voiding a payment needs a reason")
    with store.transaction():
        row = store.one("SELECT * FROM instructor_payments WHERE id = ?", (payment_id,))
        if row is None:
            raise ConflictError(f"no instructor payment with id {payment_id}")
        if row["voided_at"] is not None:
            raise ConflictError(f"payment {payment_id} is already voided")
        store.execute(
            "UPDATE instructor_payments SET voided_at = ?, voided_by = ?, void_reason = ?"
            " WHERE id = ?",
            (format_instant(now_utc()), actor, reason.strip(), payment_id),
        )
        store.audit(
            actor=actor,
            action="instructor.payment_voided",
            entity="instructor",
            entity_id=int(row["instructor_id"]),
            detail={"payment_id": payment_id, "reason": reason.strip()},
        )
        updated = store.one("SELECT * FROM instructor_payments WHERE id = ?", (payment_id,))
        assert updated is not None
        return _from_row(updated)


def instructor_statement(store: Store, instructor_id: int) -> dict[str, object]:
    """Sessions taught, paid/unpaid and totals; no stored balance."""
    instructor = get_instructor(store, instructor_id)
    rows = store.all(
        "SELECT s.id AS session_id, s.status AS status, o.title AS title,"
        " o.instructor_pay_cents_per_session AS rate,"
        " p.id AS payment_id, p.amount_cents AS paid_cents"
        " FROM class_sessions s JOIN class_offerings o ON o.id = s.offering_id"
        " LEFT JOIN instructor_payments p"
        " ON p.session_id = s.id AND p.voided_at IS NULL"
        " WHERE o.instructor_id = ? ORDER BY s.starts_at, s.id",
        (instructor_id,),
    )
    sessions = []
    taught = paid_total = unpaid_total = 0
    for row in rows:
        status = str(row["status"])
        rate = int(row["rate"])
        paid = row["paid_cents"]
        if status == "completed":
            taught += 1
            unpaid_total += max(rate - int(paid or 0), 0)
        if paid is not None:
            paid_total += int(paid)
        sessions.append(
            {
                "session_id": int(row["session_id"]),
                "title": str(row["title"]),
                "status": status,
                "rate_cents": rate,
                "payment_id": row["payment_id"],
                "paid_cents": paid,
            }
        )
    return {
        "instructor": instructor.to_dict(),
        "sessions_taught": taught,
        "paid_cents": paid_total,
        "paid": format_cents(paid_total),
        "unpaid_cents": unpaid_total,
        "unpaid": format_cents(unpaid_total),
        "sessions": sessions,
    }
