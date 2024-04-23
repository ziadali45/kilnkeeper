"""Waitlist for full resources: offer-and-claim, not silent auto-booking.

When capacity frees up, the first fitting entry is offered the slot and
its quantity is held against capacity for a claim window. Claiming runs
the full booking rule set and charges through the normal booking path;
declining or expiring releases the hold and offers the next entry.
Joining is only allowed when the booking is actually blocked by
capacity or maintenance — an entry for an available slot is dead state.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

STATUSES = ("waiting", "offered", "promoted", "declined", "expired", "cancelled")
LIVE_STATUSES = ("waiting", "offered")
OFFER_HOURS = 4
MIN_CLAIM_WINDOW = timedelta(minutes=30)


@dataclass(frozen=True)
class WaitlistEntry:
    id: int
    member_id: int
    resource_id: int
    window: Window
    quantity: int
    status: str
    expires_at: str
    offer_expires_at: str | None
    promoted_booking_id: int | None
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "resource_id": self.resource_id,
            "window": self.window.to_dict(),
            "quantity": self.quantity,
            "status": self.status,
            "expires_at": self.expires_at,
            "offer_expires_at": self.offer_expires_at,
            "promoted_booking_id": self.promoted_booking_id,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


def _from_row(row: sqlite3.Row) -> WaitlistEntry:
    return WaitlistEntry(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        resource_id=int(row["resource_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        quantity=int(row["quantity"]),
        status=str(row["status"]),
        expires_at=str(row["expires_at"]),
        offer_expires_at=row["offer_expires_at"],
        promoted_booking_id=row["promoted_booking_id"],
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
    )


def get_entry(store: Store, entry_id: int) -> WaitlistEntry:
    return _from_row(get_or_404(store, "waitlist entry", entry_id))


def queue_position(store: Store, entry: WaitlistEntry) -> int:
    """1-based position among earlier live entries with overlapping windows.

    Indicative only: promotion fit-skips entries that do not fit the
    freed capacity, so position is not a promise.
    """
    row = store.one(
        "SELECT COUNT(*) AS n FROM waitlist_entries"
        " WHERE resource_id = ? AND status IN ('waiting', 'offered')"
        " AND starts_at < ? AND ? < ends_at"
        " AND (created_at < ? OR (created_at = ? AND id < ?))",
        (
            entry.resource_id,
            format_instant(entry.window.end),
            format_instant(entry.window.start),
            entry.created_at,
            entry.created_at,
            entry.id,
        ),
    )
    return int(row["n"]) + 1 if row is not None else 1
