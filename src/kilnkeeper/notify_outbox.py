"""Notification outbox rows: enqueue, lifecycle, delivery log."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.notifications import (
    CHANNELS,
    KINDS,
    STATUSES,
    get_template,
    is_opted_out,
    render_template,
)
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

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


def enqueue_message(
    store: Store,
    *,
    member_id: int,
    kind: str,
    dedupe_key: str,
    actor: str,
    channel: str = "email",
    variables: dict[str, object] | None = None,
    subject: str | None = None,
    body: str | None = None,
    source_type: str | None = None,
    source_id: int | None = None,
    scheduled_for: datetime | None = None,
    override_reason: str = "",
    now: datetime | None = None,
) -> OutboxMessage:
    """Render and snapshot one message; dedupe replays return it."""
    actor = require_actor(actor)
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if channel not in CHANNELS:
        raise ValidationError(f"channel must be one of {CHANNELS}, got {channel!r}")
    if not dedupe_key.strip():
        raise ValidationError("dedupe_key must not be blank")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    values: dict[str, object] = dict(variables or {})
    with store.transaction():
        member = get_member(store, member_id)
        prior = store.one("SELECT * FROM notification_outbox WHERE dedupe_key = ?", (dedupe_key,))
        if prior is not None:
            existing = _from_row(prior, created=False)
            if (
                existing.member_id != member_id
                or existing.kind != kind
                or existing.channel != channel
            ):
                raise ConflictError(
                    "dedupe_key was already used for a different message",
                    details={"message_id": existing.id, "dedupe_key": dedupe_key},
                )
            return existing
        if member.status == "left" and kind not in ("overdue_balance", "manual"):
            raise ConflictError(
                f"member {member_id} has left; only balance and manual messages may queue",
                details={"member_id": member_id, "kind": kind},
            )
        if is_opted_out(store, member_id, kind, channel) and not override_reason.strip():
            raise ConflictError(
                f"member {member_id} opted out of {kind} {channel} messages",
                details={"member_id": member_id, "kind": kind, "channel": channel},
            )
        recipient = member.email if channel == "email" else (member.phone or "")
        if not recipient.strip():
            raise ValidationError(f"member {member_id} has no {channel} recipient on file")
        values.setdefault("member_name", member.name)
        if subject is None or body is None:
            template = get_template(store, kind, channel)
            rendered_subject, rendered_body = render_template(
                kind, template.subject, template.body, values
            )
            subject = rendered_subject if subject is None else subject
            body = rendered_body if body is None else body
        else:
            subject, body = render_template(kind, subject, body, values)
        stamp = format_instant(now or now_utc())
        cursor = store.execute(
            "INSERT INTO notification_outbox (member_id, kind, channel,"
            " recipient, subject, body, variables_json, dedupe_key,"
            " source_type, source_id, scheduled_for, created_by,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                kind,
                channel,
                recipient,
                subject,
                body,
                json.dumps(values, sort_keys=True, default=str),
                dedupe_key,
                source_type,
                source_id,
                format_instant(scheduled_for) if scheduled_for else None,
                actor,
                stamp,
                stamp,
            ),
        )
        message_id = int(cursor.lastrowid or 0)
        # Audit carries kind/channel/source only — never recipient,
        # subject or body (PII stays in the row and the export file).
        store.audit(
            actor=actor,
            action="notify.enqueued",
            entity="notification_outbox",
            entity_id=message_id,
            detail={
                "kind": kind,
                "channel": channel,
                "source_type": source_type,
                "source_id": source_id,
                "override": bool(override_reason.strip()),
            },
        )
        return get_message(store, message_id)
