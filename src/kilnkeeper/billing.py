"""Billing: charges, payments, balances and statements.

Money owed is a ledger, not a mutable balance column. A member's balance
is always derived — non-voided charges minus non-voided payments — so it
can never drift from the entries that explain it. Mistakes are voided
with a reason, never deleted or edited in place.

Charges raised by the system (a booking price, a cancellation fee, a
firing fee) carry a ``(source_type, source_id, kind)`` identity with a
unique index behind it. Raising the same charge twice — a retried command,
a re-run unload — returns the existing charge instead of double-charging
the member. Manual charges and signed adjustments have no source and are
always new entries.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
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
        return {
            "id": self.id,
            "member_id": self.member_id,
            "kind": self.kind,
            "amount_cents": self.amount_cents,
            "amount": format_cents(self.amount_cents),
            "description": self.description,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "voided_at": self.voided_at,
            "void_reason": self.void_reason,
        }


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
        return {
            "id": self.id,
            "member_id": self.member_id,
            "amount_cents": self.amount_cents,
            "amount": format_cents(self.amount_cents),
            "method": self.method,
            "reference": self.reference,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "received_by": self.received_by,
            "created_at": self.created_at,
            "voided_at": self.voided_at,
            "void_reason": self.void_reason,
        }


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


def create_charge(
    store: Store,
    *,
    member_id: int,
    kind: str,
    amount_cents: int,
    description: str,
    actor: str,
    source_type: str | None = None,
    source_id: int | None = None,
) -> Charge:
    """Raise a charge; sourced charges are idempotent per source identity."""
    actor = require_actor(actor)
    if kind not in CHARGE_KINDS:
        raise ValidationError(f"kind must be one of {CHARGE_KINDS}, got {kind!r}")
    if amount_cents == 0:
        raise ValidationError("a charge of zero is not a charge; skip it instead")
    if kind != "adjustment" and amount_cents < 0:
        raise ValidationError("only adjustments may be negative")
    cleaned = description.strip()
    if not cleaned:
        raise ValidationError("a charge needs a description")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    with store.transaction():
        get_member(store, member_id)
        if source_type is not None and source_id is not None:
            existing = find_source_charge(
                store, source_type=source_type, source_id=source_id, kind=kind
            )
            if existing is not None:
                return existing
        cursor = store.execute(
            "INSERT INTO charges (member_id, kind, amount_cents, description,"
            " source_type, source_id, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                kind,
                amount_cents,
                cleaned,
                source_type,
                source_id,
                actor,
                _stamp(),
            ),
        )
        charge_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="charge.created",
            entity="charge",
            entity_id=charge_id,
            detail={"member_id": member_id, "kind": kind, "amount_cents": amount_cents},
        )
        return get_charge(store, charge_id)


def find_source_payment(
    store: Store, *, source_type: str, source_id: int, method: str
) -> Payment | None:
    row = store.one(
        "SELECT * FROM payments WHERE source_type = ? AND source_id = ? AND method = ?",
        (source_type, source_id, method),
    )
    return None if row is None else _payment_from_row(row)


def record_payment(
    store: Store,
    *,
    member_id: int,
    amount_cents: int,
    actor: str,
    method: str = "cash",
    reference: str = "",
    source_type: str | None = None,
    source_id: int | None = None,
) -> Payment:
    actor = require_actor(actor)
    if method not in ALL_PAYMENT_METHODS:
        raise ValidationError(f"method must be one of {ALL_PAYMENT_METHODS}, got {method!r}")
    if method == "gift_card" and source_type is None:
        raise ValidationError("gift_card payments must carry a source identity")
    if amount_cents <= 0:
        raise ValidationError("a payment must be greater than zero")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    with store.transaction():
        get_member(store, member_id)
        if source_type is not None and source_id is not None:
            existing = find_source_payment(
                store, source_type=source_type, source_id=source_id, method=method
            )
            if existing is not None:
                if existing.member_id != member_id or existing.amount_cents != amount_cents:
                    raise ConflictError(
                        "source payment already recorded with different terms",
                        details={"payment_id": existing.id},
                    )
                return existing
        cursor = store.execute(
            "INSERT INTO payments (member_id, amount_cents, method, reference,"
            " source_type, source_id, received_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                amount_cents,
                method,
                reference.strip(),
                source_type,
                source_id,
                actor,
                _stamp(),
            ),
        )
        payment_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="payment.recorded",
            entity="payment",
            entity_id=payment_id,
            detail={"member_id": member_id, "amount_cents": amount_cents, "method": method},
        )
        return get_payment(store, payment_id)


def void_charge(store: Store, charge_id: int, *, actor: str, reason: str) -> Charge:
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("voiding a charge needs a reason")
    with store.transaction():
        charge = get_charge(store, charge_id)
        if charge.is_voided:
            raise ConflictError(f"charge {charge_id} is already voided")
        if charge.kind == "gift_card":
            raise ConflictError(
                "void the gift card itself; its issuance charge follows the card",
                details={"charge_id": charge_id, "source_id": charge.source_id},
            )
        store.execute(
            "UPDATE charges SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
            (_stamp(), actor, cleaned, charge_id),
        )
        store.audit(
            actor=actor,
            action="charge.voided",
            entity="charge",
            entity_id=charge_id,
            detail={"reason": cleaned},
        )
        return get_charge(store, charge_id)


def void_payment(store: Store, payment_id: int, *, actor: str, reason: str) -> Payment:
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("voiding a payment needs a reason")
    with store.transaction():
        payment = get_payment(store, payment_id)
        if payment.is_voided:
            raise ConflictError(f"payment {payment_id} is already voided")
        if payment.method == "gift_card":
            raise ConflictError(
                "reverse the gift card redemption instead of voiding its payment",
                details={"payment_id": payment_id, "source_id": payment.source_id},
            )
        store.execute(
            "UPDATE payments SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
            (_stamp(), actor, cleaned, payment_id),
        )
        store.audit(
            actor=actor,
            action="payment.voided",
            entity="payment",
            entity_id=payment_id,
            detail={"reason": cleaned},
        )
        return get_payment(store, payment_id)


def member_balance_cents(store: Store, member_id: int) -> int:
    """What the member owes: non-voided charges minus non-voided payments."""
    get_member(store, member_id)
    charges = store.scalar(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM charges"
        " WHERE member_id = ? AND voided_at IS NULL",
        (member_id,),
    )
    payments = store.scalar(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM payments"
        " WHERE member_id = ? AND voided_at IS NULL",
        (member_id,),
    )
    charges_total = charges if isinstance(charges, int) else 0
    payments_total = payments if isinstance(payments, int) else 0
    return charges_total - payments_total


def list_charges(
    store: Store,
    *,
    member_id: int,
    include_voided: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[Charge]:
    get_member(store, member_id)
    builder = ClauseBuilder().eq("member_id", member_id)
    if not include_voided:
        builder.raw("voided_at IS NULL")
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM charges{builder.where()} ORDER BY created_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_charge_from_row(row) for row in rows]


def list_payments(
    store: Store,
    *,
    member_id: int,
    include_voided: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[Payment]:
    get_member(store, member_id)
    builder = ClauseBuilder().eq("member_id", member_id)
    if not include_voided:
        builder.raw("voided_at IS NULL")
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM payments{builder.where()} ORDER BY created_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_payment_from_row(row) for row in rows]
