"""Commission milestones: staged work, charged on completion.

Milestone amounts plus the deposit may not exceed the total; waived
milestone amounts fall into the final charge at ready, so billed
equals the total exactly at delivery.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.commissions import get_commission
from kilnkeeper.errors import NotFoundError
from kilnkeeper.store import Store

STATUSES = ("pending", "done", "waived")


@dataclass(frozen=True)
class Milestone:
    id: int
    commission_id: int
    sequence: int
    name: str
    amount_cents: int
    due_on: str | None
    status: str
    completed_at: str | None
    charge_id: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "commission_id": self.commission_id,
            "sequence": self.sequence,
            "name": self.name,
            "amount_cents": self.amount_cents,
            "due_on": self.due_on,
            "status": self.status,
            "completed_at": self.completed_at,
            "charge_id": self.charge_id,
        }


def _from_row(row: sqlite3.Row) -> Milestone:
    return Milestone(
        id=int(row["id"]),
        commission_id=int(row["commission_id"]),
        sequence=int(row["sequence"]),
        name=str(row["name"]),
        amount_cents=int(row["amount_cents"]),
        due_on=row["due_on"],
        status=str(row["status"]),
        completed_at=row["completed_at"],
        charge_id=row["charge_id"],
    )


def list_milestones(store: Store, commission_id: int) -> list[Milestone]:
    get_commission(store, commission_id)
    rows = store.all(
        "SELECT * FROM commission_milestones WHERE commission_id = ? ORDER BY sequence, id",
        (commission_id,),
    )
    return [_from_row(row) for row in rows]


def get_milestone(store: Store, milestone_id: int) -> Milestone:
    row = store.one("SELECT * FROM commission_milestones WHERE id = ?", (milestone_id,))
    if row is None:
        raise NotFoundError(
            f"no commission milestone with id {milestone_id}",
            details={"milestone_id": milestone_id},
        )
    return _from_row(row)
