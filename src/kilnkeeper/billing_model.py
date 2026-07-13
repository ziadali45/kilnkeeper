"""Charge and payment records and read queries.

Split from :mod:`kilnkeeper.billing` (ledger writes); ``billing``
re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass

from kilnkeeper.money import format_cents
from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store
from kilnkeeper.timewin import now_utc


def _stamp() -> str:
    """Ledger timestamps keep microseconds so statement order is insertion order."""
    return now_utc().strftime("%Y-%m-%dT%H:%M:%S.%fZ")


CHARGE_KINDS = (
    "booking",
    "cancellation",
    "firing",
    "manual",
    "adjustment",
    "membership",
    "glaze",
    "class",
    "shop",
    "commission",
    "gift_card",
    "exhibition",
    "storage",
    "tool",
    "late_fee",
)
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
ALL_PAYMENT_METHODS = (*PAYMENT_METHODS, "gift_card")


@dataclass(frozen=True)
class Charge:
    id: int
    member_id: int
    kind: str
    amount_cents: int
    description: str
    source_type: str | None
    source_id: int | None
    created_by: str
    created_at: str
    voided_at: str | None
    void_reason: str | None

    @property
    def is_voided(self) -> bool:
        return self.voided_at is not None

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "amount": format_cents(self.amount_cents)}


@dataclass(frozen=True)
class Payment:
    id: int
    member_id: int
    amount_cents: int
    method: str
    reference: str
    source_type: str | None
    source_id: int | None
    received_by: str
    created_at: str
    voided_at: str | None
    void_reason: str | None

    @property
    def is_voided(self) -> bool:
        return self.voided_at is not None

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "amount": format_cents(self.amount_cents)}


def _charge_from_row(row: sqlite3.Row) -> Charge:
    return Charge(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        kind=str(row["kind"]),
        amount_cents=int(row["amount_cents"]),
        description=str(row["description"]),
        source_type=row["source_type"],
        source_id=row["source_id"],
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
        voided_at=row["voided_at"],
        void_reason=row["void_reason"],
    )


def _payment_from_row(row: sqlite3.Row) -> Payment:
    return Payment(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        amount_cents=int(row["amount_cents"]),
        method=str(row["method"]),
        reference=str(row["reference"]),
        source_type=row["source_type"],
        source_id=row["source_id"],
        received_by=str(row["received_by"]),
        created_at=str(row["created_at"]),
        voided_at=row["voided_at"],
        void_reason=row["void_reason"],
    )


def get_charge(store: Store, charge_id: int) -> Charge:
    return _charge_from_row(get_or_404(store, "charge", charge_id))


def get_payment(store: Store, payment_id: int) -> Payment:
    return _payment_from_row(get_or_404(store, "payment", payment_id))


def find_source_charge(
    store: Store, *, source_type: str, source_id: int, kind: str
) -> Charge | None:
    row = store.one(
        "SELECT * FROM charges WHERE source_type = ? AND source_id = ? AND kind = ?",
        (source_type, source_id, kind),
    )
    return None if row is None else _charge_from_row(row)
