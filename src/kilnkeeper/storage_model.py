"""Storage records and read queries: units and who holds them."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass

from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

UNIT_KINDS = ("locker", "shelf", "cubby")
UNIT_STATUSES = ("active", "damaged", "retired")
ASSIGNMENT_STATUSES = ("active", "released", "cancelled")


@dataclass(frozen=True)
class StorageUnit:
    id: int
    code: str
    kind: str
    location: str
    size_label: str
    monthly_fee_cents: int
    deposit_cents: int
    status: str
    notes: str

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "monthly_fee": format_cents(self.monthly_fee_cents),
            "deposit": format_cents(self.deposit_cents),
        }


def _unit_from_row(row: sqlite3.Row) -> StorageUnit:
    return StorageUnit(
        id=int(row["id"]),
        code=str(row["code"]),
        kind=str(row["kind"]),
        location=str(row["location"]),
        size_label=str(row["size_label"]),
        monthly_fee_cents=int(row["monthly_fee_cents"]),
        deposit_cents=int(row["deposit_cents"]),
        status=str(row["status"]),
        notes=str(row["notes"]),
    )


def get_unit(store: Store, unit_id: int) -> StorageUnit:
    return _unit_from_row(get_or_404(store, "storage unit", unit_id))


def find_unit_by_code(store: Store, code: str) -> StorageUnit | None:
    row = store.one("SELECT * FROM storage_units WHERE code = ?", (code.strip().upper(),))
    return None if row is None else _unit_from_row(row)


def list_units(
    store: Store,
    *,
    kind: str | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[StorageUnit]:
    builder = ClauseBuilder().choice("kind", kind, UNIT_KINDS)
    builder.choice("status", status, UNIT_STATUSES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM storage_units{builder.where()} ORDER BY code, id{page}",
        [*builder.params, *page_params],
    )
    return [_unit_from_row(row) for row in rows]


@dataclass(frozen=True)
class StorageAssignment:
    id: int
    unit_id: int
    member_id: int
    starts_on: str
    ends_on: str
    monthly_fee_cents: int
    deposit_cents: int
    status: str
    contents_note: str
    released_on: str | None
    release_note: str
    damage_fee_cents: int

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "monthly_fee": format_cents(self.monthly_fee_cents),
            "deposit": format_cents(self.deposit_cents),
            "damage_fee": format_cents(self.damage_fee_cents),
        }


def _assignment_from_row(row: sqlite3.Row) -> StorageAssignment:
    return StorageAssignment(
        id=int(row["id"]),
        unit_id=int(row["unit_id"]),
        member_id=int(row["member_id"]),
        starts_on=str(row["starts_on"]),
        ends_on=str(row["ends_on"]),
        monthly_fee_cents=int(row["monthly_fee_cents"]),
        deposit_cents=int(row["deposit_cents"]),
        status=str(row["status"]),
        contents_note=str(row["contents_note"]),
        released_on=row["released_on"],
        release_note=str(row["release_note"]),
        damage_fee_cents=int(row["damage_fee_cents"]),
    )


def get_assignment(store: Store, assignment_id: int) -> StorageAssignment:
    return _assignment_from_row(get_or_404(store, "storage assignment", assignment_id))


def list_assignments(
    store: Store,
    *,
    member_id: int | None = None,
    unit_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[StorageAssignment]:
    builder = ClauseBuilder().eq("member_id", member_id).eq("unit_id", unit_id)
    builder.choice("status", status, ASSIGNMENT_STATUSES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM storage_assignments{builder.where()} ORDER BY ends_on, id{page}",
        [*builder.params, *page_params],
    )
    return [_assignment_from_row(row) for row in rows]


def live_assignment_for_unit(store: Store, unit_id: int) -> StorageAssignment | None:
    row = store.one(
        "SELECT * FROM storage_assignments WHERE unit_id = ? AND status = 'active'",
        (unit_id,),
    )
    return None if row is None else _assignment_from_row(row)
