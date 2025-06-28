"""Timesheets: completed shifts become pay, paid once per shift."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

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
