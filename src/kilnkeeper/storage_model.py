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
