"""Outbox message record and read queries.

Split from :mod:`kilnkeeper.notify_outbox` (enqueue and delivery
lifecycle); ``notify_outbox`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass

from kilnkeeper.notifications import KINDS, STATUSES
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class OutboxMessage:
    id: int
    member_id: int
    kind: str
    channel: str
    recipient: str
    subject: str
    body: str
    dedupe_key: str
    source_type: str | None
    source_id: int | None
    status: str
    scheduled_for: str | None
    attempt_count: int
    last_error: str
    created_at: str
    created: bool = True

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _from_row(row: sqlite3.Row, *, created: bool = True) -> OutboxMessage:
    return OutboxMessage(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        kind=str(row["kind"]),
        channel=str(row["channel"]),
        recipient=str(row["recipient"]),
        subject=str(row["subject"]),
        body=str(row["body"]),
        dedupe_key=str(row["dedupe_key"]),
        source_type=row["source_type"],
        source_id=row["source_id"],
        status=str(row["status"]),
        scheduled_for=row["scheduled_for"],
        attempt_count=int(row["attempt_count"]),
        last_error=str(row["last_error"]),
        created_at=str(row["created_at"]),
        created=created,
    )


def get_message(store: Store, message_id: int) -> OutboxMessage:
    return _from_row(get_or_404(store, "notification", message_id))


def list_messages(
    store: Store,
    *,
    status: str | None = None,
    kind: str | None = None,
    member_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[OutboxMessage]:
    builder = (
        ClauseBuilder()
        .choice("status", status, STATUSES)
        .choice("kind", kind, KINDS)
        .eq("member_id", member_id)
    )
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM notification_outbox{builder.where()} ORDER BY id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]
