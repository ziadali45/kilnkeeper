"""Custom commissions: quoted work for a client member.

Lifecycle: quoted -> accepted -> in_progress -> ready -> delivered,
or cancelled with a settlement. Terms (deposit, nonrefundable share,
cancellation fee) snapshot at creation. Money moves through billing:
deposit charged at acceptance, milestones when completed, the
remainder at ready, so billed equals the total at delivery.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

STATUSES = ("quoted", "accepted", "in_progress", "ready", "delivered", "cancelled")
OPEN_STATUSES = ("quoted", "accepted", "in_progress", "ready")
DISPOSITIONS = ("returned_as_is", "studio_keeps", "discard", "client_abandons")


@dataclass(frozen=True)
class Commission:
    id: int
    client_member_id: int
    maker_member_id: int | None
    title: str
    description: str
    quantity: int
    status: str
    total_price_cents: int
    deposit_percent: int
    deposit_due_cents: int
    nonrefundable_deposit_percent: int
    cancellation_fee_percent: int
    cancellation_terms: str
    due_on: str | None
    clay_body: str
    glaze_notes: str
    notes: str
    accepted_at: str | None
    deposit_waived_at: str | None
    ready_at: str | None
    delivered_at: str | None
    cancelled_at: str | None
    cancel_reason: str | None
    piece_disposition: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "client_member_id": self.client_member_id,
            "maker_member_id": self.maker_member_id,
            "title": self.title,
            "description": self.description,
            "quantity": self.quantity,
            "status": self.status,
            "total_price_cents": self.total_price_cents,
            "deposit_percent": self.deposit_percent,
            "deposit_due_cents": self.deposit_due_cents,
            "nonrefundable_deposit_percent": self.nonrefundable_deposit_percent,
            "cancellation_fee_percent": self.cancellation_fee_percent,
            "cancellation_terms": self.cancellation_terms,
            "due_on": self.due_on,
            "clay_body": self.clay_body,
            "glaze_notes": self.glaze_notes,
            "notes": self.notes,
            "accepted_at": self.accepted_at,
            "deposit_waived_at": self.deposit_waived_at,
            "ready_at": self.ready_at,
            "delivered_at": self.delivered_at,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
            "piece_disposition": self.piece_disposition,
        }


def _from_row(row: sqlite3.Row) -> Commission:
    return Commission(
        id=int(row["id"]),
        client_member_id=int(row["client_member_id"]),
        maker_member_id=row["maker_member_id"],
        title=str(row["title"]),
        description=str(row["description"]),
        quantity=int(row["quantity"]),
        status=str(row["status"]),
        total_price_cents=int(row["total_price_cents"]),
        deposit_percent=int(row["deposit_percent"]),
        deposit_due_cents=int(row["deposit_due_cents"]),
        nonrefundable_deposit_percent=int(row["nonrefundable_deposit_percent"]),
        cancellation_fee_percent=int(row["cancellation_fee_percent"]),
        cancellation_terms=str(row["cancellation_terms"]),
        due_on=row["due_on"],
        clay_body=str(row["clay_body"]),
        glaze_notes=str(row["glaze_notes"]),
        notes=str(row["notes"]),
        accepted_at=row["accepted_at"],
        deposit_waived_at=row["deposit_waived_at"],
        ready_at=row["ready_at"],
        delivered_at=row["delivered_at"],
        cancelled_at=row["cancelled_at"],
        cancel_reason=row["cancel_reason"],
        piece_disposition=row["piece_disposition"],
    )


def get_commission(store: Store, commission_id: int) -> Commission:
    return _from_row(get_or_404(store, "commission", commission_id))
