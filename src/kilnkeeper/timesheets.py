"""Timesheets: completed shifts become pay, paid once per shift."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.billing import PAYMENT_METHODS
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.shifts import get_shift, list_shifts
from kilnkeeper.staff import get_staff
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class ShiftPayment:
    id: int
    shift_id: int
    staff_id: int
    amount_cents: int
    method: str
    reference: str
    voided: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "shift_id": self.shift_id,
            "staff_id": self.staff_id,
            "amount_cents": self.amount_cents,
            "method": self.method,
            "reference": self.reference,
            "voided": self.voided,
        }


def _payment_from_row(row: sqlite3.Row) -> ShiftPayment:
    return ShiftPayment(
        id=int(row["id"]),
        shift_id=int(row["shift_id"]),
        staff_id=int(row["staff_id"]),
        amount_cents=int(row["amount_cents"]),
        method=str(row["method"]),
        reference=str(row["reference"]),
        voided=row["voided_at"] is not None,
    )


def _paid_shift_ids(store: Store, staff_id: int) -> set[int]:
    return {
        int(row["shift_id"])
        for row in store.all(
            "SELECT shift_id FROM shift_payments WHERE staff_id = ? AND voided_at IS NULL",
            (staff_id,),
        )
    }


def timesheet(
    store: Store,
    staff_id: int,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, object]:
    """Completed shifts for one person, paid and unpaid split out."""
    if start is not None and end is not None and start >= end:
        raise ValidationError("timesheet start must be before its end")
    member = get_staff(store, staff_id)
    paid_ids = _paid_shift_ids(store, staff_id)
    rows: list[dict[str, object]] = []
    # Page through every completed shift: a silent cap would make
    # later shifts permanently unpayable and hide them from totals.
    completed = []
    offset = 0
    while True:
        page = list_shifts(store, staff_id=staff_id, status="completed", limit=500, offset=offset)
        completed.extend(page)
        if len(page) < 500:
            break
        offset += 500
    for shift in completed:
        if start is not None and shift.window.end <= start:
            continue
        if end is not None and shift.window.start >= end:
            continue
        row = shift.to_dict()
        row["paid"] = shift.id in paid_ids
        rows.append(row)
    unpaid = [row for row in rows if not row["paid"]]
    return {
        "staff": member.to_dict(),
        "shifts": rows,
        "completed_minutes": sum(int(str(row["minutes"])) for row in rows),
        "earned_cents": sum(int(str(row["pay_cents"])) for row in rows),
        "unpaid_cents": sum(int(str(row["pay_cents"])) for row in unpaid),
        "unpaid_shift_ids": [int(str(row["id"])) for row in unpaid],
    }


def pay_shift(
    store: Store,
    shift_id: int,
    *,
    actor: str,
    method: str = "transfer",
    reference: str = "",
) -> ShiftPayment:
    """Pay one completed shift; a second payment is refused, not doubled."""
    actor = require_actor(actor)
    if method not in PAYMENT_METHODS:
        raise ValidationError(f"method must be one of {PAYMENT_METHODS}")
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift.status != "completed":
            raise ConflictError(f"a {shift.status} shift cannot be paid")
        if shift.pay_cents <= 0:
            raise ConflictError(f"shift {shift_id} has no pay due")
        prior = store.one(
            "SELECT * FROM shift_payments WHERE shift_id = ? AND voided_at IS NULL",
            (shift_id,),
        )
        if prior is not None:
            raise ConflictError(
                f"shift {shift_id} already paid",
                details={"shift_id": shift_id, "payment_id": int(prior["id"])},
            )
        cursor = store.execute(
            "INSERT INTO shift_payments (shift_id, staff_id, amount_cents, method,"
            " reference, paid_by, paid_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                shift_id,
                shift.staff_id,
                shift.pay_cents,
                method,
                reference.strip(),
                actor,
                format_instant(now_utc()),
            ),
        )
        payment_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="staff_shift.paid",
            entity="staff_shift",
            entity_id=shift_id,
            detail={"amount_cents": shift.pay_cents, "method": method},
        )
        row = store.one("SELECT * FROM shift_payments WHERE id = ?", (payment_id,))
        assert row is not None
        return _payment_from_row(row)


def pay_timesheet(
    store: Store,
    staff_id: int,
    *,
    actor: str,
    method: str = "transfer",
    reference: str = "",
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[ShiftPayment]:
    """Pay every unpaid completed shift for one person atomically."""
    actor = require_actor(actor)
    with store.transaction():
        sheet = timesheet(store, staff_id, start=start, end=end)
        unpaid = sheet["unpaid_shift_ids"]
        assert isinstance(unpaid, list)
        return [
            pay_shift(store, int(str(shift_id)), actor=actor, method=method, reference=reference)
            for shift_id in unpaid
        ]


def void_shift_payment(store: Store, payment_id: int, *, actor: str, reason: str) -> ShiftPayment:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("voiding a shift payment needs a reason")
    with store.transaction():
        row = store.one("SELECT * FROM shift_payments WHERE id = ?", (payment_id,))
        if row is None:
            raise ValidationError(f"no shift payment with id {payment_id}")
        if row["voided_at"] is not None:
            raise ConflictError(f"shift payment {payment_id} already voided")
        store.execute(
            "UPDATE shift_payments SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
            (format_instant(now_utc()), actor, reason.strip(), payment_id),
        )
        store.audit(
            actor=actor,
            action="staff_shift.payment_voided",
            entity="staff_shift",
            entity_id=int(row["shift_id"]),
            detail={"payment_id": payment_id, "reason": reason.strip()},
        )
        updated = store.one("SELECT * FROM shift_payments WHERE id = ?", (payment_id,))
        assert updated is not None
        return _payment_from_row(updated)
