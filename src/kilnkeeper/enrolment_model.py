"""Enrolment record and read queries.

Split from :mod:`kilnkeeper.enrolments` (seats, fees, refunds);
``enrolments`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

STATUSES = ("enrolled", "waitlisted", "withdrawn", "completed")


@dataclass(frozen=True)
class Enrolment:
    id: int
    offering_id: int
    member_id: int
    status: str
    enrolled_at: str
    withdrawn_at: str | None
    fee_charged_cents: int
    refund_cents: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "offering_id": self.offering_id,
            "member_id": self.member_id,
            "status": self.status,
            "enrolled_at": self.enrolled_at,
            "withdrawn_at": self.withdrawn_at,
            "fee_charged_cents": self.fee_charged_cents,
            "fee_charged": format_cents(self.fee_charged_cents),
            "refund_cents": self.refund_cents,
        }


_SELECT = (
    "SELECT e.*, COALESCE(SUM(r.amount_cents), 0) AS refund_cents"
    " FROM enrolments e LEFT JOIN enrolment_refunds r ON r.enrolment_id = e.id"
)


def _from_row(row: sqlite3.Row) -> Enrolment:
    return Enrolment(
        id=int(row["id"]),
        offering_id=int(row["offering_id"]),
        member_id=int(row["member_id"]),
        status=str(row["status"]),
        enrolled_at=str(row["enrolled_at"]),
        withdrawn_at=row["withdrawn_at"],
        fee_charged_cents=int(row["fee_charged_cents"]),
        refund_cents=int(row["refund_cents"]),
    )


def get_enrolment(store: Store, enrolment_id: int) -> Enrolment:
    get_or_404(store, "enrolment", enrolment_id)
    row = store.one(f"{_SELECT} WHERE e.id = ? GROUP BY e.id", (enrolment_id,))
    assert row is not None  # existence checked above
    return _from_row(row)


def list_enrolments(
    store: Store,
    *,
    offering_id: int | None = None,
    member_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Enrolment]:
    builder = (
        ClauseBuilder()
        .eq("offering_id", offering_id)
        .eq("member_id", member_id)
        .choice("status", status, STATUSES)
    )
    page, page_params = page_clause(limit, offset)
    sql = f"{_SELECT}{builder.where()} GROUP BY e.id ORDER BY e.enrolled_at, e.id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]
