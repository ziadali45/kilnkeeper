"""Staff: the people who run the studio, optionally linked to members."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

ROLES = ("desk", "technician", "instructor", "manager")
STATUSES = ("active", "inactive")


@dataclass(frozen=True)
class StaffMember:
    id: int
    name: str
    member_id: int | None
    role: str
    hourly_rate_cents: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "member_id": self.member_id,
            "role": self.role,
            "hourly_rate_cents": self.hourly_rate_cents,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> StaffMember:
    return StaffMember(
        id=int(row["id"]),
        name=str(row["name"]),
        member_id=row["member_id"],
        role=str(row["role"]),
        hourly_rate_cents=int(row["hourly_rate_cents"]),
        status=str(row["status"]),
    )


def get_staff(store: Store, staff_id: int) -> StaffMember:
    return _from_row(get_or_404(store, "staff", staff_id))


def list_staff(
    store: Store,
    *,
    status: str | None = None,
    role: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[StaffMember]:
    from kilnkeeper.query import ClauseBuilder, page_clause

    builder = ClauseBuilder().choice("status", status, STATUSES).choice("role", role, ROLES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM staff{builder.where()} ORDER BY name, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]

