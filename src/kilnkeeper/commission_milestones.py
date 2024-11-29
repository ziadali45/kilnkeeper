"""Commission milestones: staged work, charged on completion.

Milestone amounts plus the deposit may not exceed the total; waived
milestone amounts fall into the final charge at ready, so billed
equals the total exactly at delivery.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.commissions import get_commission
from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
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


def milestone_total_cents(store: Store, commission_id: int) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total"
        " FROM commission_milestones WHERE commission_id = ? AND status != 'waived'",
        (commission_id,),
    )
    return int(row["total"]) if row is not None else 0


def add_milestone(
    store: Store,
    commission_id: int,
    *,
    name: str,
    actor: str,
    amount_cents: int = 0,
    due_on: str | None = None,
    note: str = "",
) -> Milestone:
    actor = require_actor(actor)
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError("milestone name must not be blank")
    if amount_cents < 0:
        raise ValidationError("milestone amount must not be negative")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status not in ("quoted", "accepted", "in_progress"):
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " milestones can no longer be added",
                details={"commission_id": commission_id, "status": commission.status},
            )
        headroom = (
            commission.total_price_cents
            - commission.deposit_due_cents
            - milestone_total_cents(store, commission_id)
        )
        if amount_cents > headroom:
            raise ConflictError(
                f"milestone amount {amount_cents} exceeds the {headroom} cents"
                " left after deposit and earlier milestones",
                details={"commission_id": commission_id, "headroom_cents": headroom},
            )
        row = store.one(
            "SELECT COALESCE(MAX(sequence), 0) AS top FROM commission_milestones"
            " WHERE commission_id = ?",
            (commission_id,),
        )
        sequence = (int(row["top"]) if row is not None else 0) + 1
        cursor = store.execute(
            "INSERT INTO commission_milestones (commission_id, sequence, name,"
            " amount_cents, due_on, status, note)"
            " VALUES (?, ?, ?, ?, ?, 'pending', ?)",
            (commission_id, sequence, cleaned, amount_cents, due_on, note),
        )
        milestone_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="commission.milestone_added",
            entity="commission",
            entity_id=commission_id,
            detail={"milestone_id": milestone_id, "amount_cents": amount_cents},
        )
        return get_milestone(store, milestone_id)
