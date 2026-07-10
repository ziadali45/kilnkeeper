"""Storage rentals: lockers, shelves and cubbies rented to members.

Fees and deposits snapshot onto the assignment at the moment it is
made, so repricing a unit never rewrites what a member already agreed
to. Money moves only through billing charges with source identities,
which makes every retried command idempotent.
"""

from __future__ import annotations

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.storage_model import (
    UNIT_KINDS,
    UNIT_STATUSES,
    StorageUnit,
    find_unit_by_code,
    get_unit,
    live_assignment_for_unit,
)
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

MAX_FEE_CENTS = 100_000_000


def _clean_code(raw: str) -> str:
    code = raw.strip().upper()
    if not code:
        raise ValidationError("storage units need a code")
    if len(code) > 32:
        raise ValidationError("storage unit code must be at most 32 characters")
    if any(character.isspace() for character in code):
        raise ValidationError("storage unit code must not contain spaces")
    return code


def _check_cents(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of cents")
    if not 0 <= value <= MAX_FEE_CENTS:
        raise ValidationError(f"{field} must be between 0 and {MAX_FEE_CENTS} cents")
    return value


def create_unit(
    store: Store,
    *,
    code: str,
    kind: str,
    monthly_fee_cents: int,
    actor: str,
    deposit_cents: int = 0,
    location: str = "",
    size_label: str = "",
    notes: str = "",
) -> StorageUnit:
    actor = require_actor(actor)
    cleaned = _clean_code(code)
    if kind not in UNIT_KINDS:
        raise ValidationError(f"kind must be one of {UNIT_KINDS}, got {kind!r}")
    fee = _check_cents(monthly_fee_cents, "monthly_fee_cents")
    deposit = _check_cents(deposit_cents, "deposit_cents")
    with store.transaction():
        existing = find_unit_by_code(store, cleaned)
        if existing is not None:
            raise ConflictError(
                f"storage unit {cleaned} already exists",
                details={"unit_id": existing.id},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO storage_units (code, kind, location, size_label,"
            " monthly_fee_cents, deposit_cents, notes, created_by,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned,
                kind,
                location.strip(),
                size_label.strip(),
                fee,
                deposit,
                notes.strip(),
                actor,
                stamp,
                stamp,
            ),
        )
        unit_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="storage_unit.created",
            entity="storage_unit",
            entity_id=unit_id,
            detail={"code": cleaned, "kind": kind},
        )
        return get_unit(store, unit_id)


def set_unit_status(store: Store, unit_id: int, status: str, *, actor: str) -> StorageUnit:
    actor = require_actor(actor)
    if status not in UNIT_STATUSES:
        raise ValidationError(f"status must be one of {UNIT_STATUSES}, got {status!r}")
    with store.transaction():
        unit = get_unit(store, unit_id)
        if status != "active" and live_assignment_for_unit(store, unit_id) is not None:
            raise ConflictError(
                f"storage unit {unit.code} is assigned; release it before marking {status}"
            )
        store.execute(
            "UPDATE storage_units SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), unit_id),
        )
        store.audit(
            actor=actor,
            action="storage_unit.status_changed",
            entity="storage_unit",
            entity_id=unit_id,
            detail={"from": unit.status, "to": status},
        )
        return get_unit(store, unit_id)


def reprice_unit(
    store: Store,
    unit_id: int,
    *,
    monthly_fee_cents: int,
    deposit_cents: int,
    actor: str,
) -> StorageUnit:
    """Change terms for future assignments; live ones keep their snapshot."""
    actor = require_actor(actor)
    fee = _check_cents(monthly_fee_cents, "monthly_fee_cents")
    deposit = _check_cents(deposit_cents, "deposit_cents")
    with store.transaction():
        unit = get_unit(store, unit_id)
        store.execute(
            "UPDATE storage_units SET monthly_fee_cents = ?, deposit_cents = ?,"
            " updated_at = ? WHERE id = ?",
            (fee, deposit, format_instant(now_utc()), unit_id),
        )
        store.audit(
            actor=actor,
            action="storage_unit.repriced",
            entity="storage_unit",
            entity_id=unit_id,
            detail={
                "old_fee_cents": unit.monthly_fee_cents,
                "new_fee_cents": fee,
                "old_deposit_cents": unit.deposit_cents,
                "new_deposit_cents": deposit,
            },
        )
        return get_unit(store, unit_id)
