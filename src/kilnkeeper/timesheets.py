"""Timesheets: completed shifts become pay, paid once per shift."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.staff import get_staff
from kilnkeeper.store import Store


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
    from kilnkeeper.shifts import list_shifts

    member = get_staff(store, staff_id)
    paid_ids = _paid_shift_ids(store, staff_id)
    rows: list[dict[str, object]] = []
    for shift in list_shifts(store, staff_id=staff_id, status="completed", limit=1000):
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
