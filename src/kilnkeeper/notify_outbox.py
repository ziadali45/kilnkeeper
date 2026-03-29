"""Notification outbox rows: enqueue, lifecycle, delivery log."""

from __future__ import annotations

import json
from datetime import datetime

from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.members import get_member
from kilnkeeper.notifications import (
    CHANNELS,
    KINDS,
    get_template,
    is_opted_out,
    render_template,
)
from kilnkeeper.notify_model import MAX_ATTEMPTS as MAX_ATTEMPTS  # re-export
from kilnkeeper.notify_model import OutboxMessage as OutboxMessage  # re-export
from kilnkeeper.notify_model import _from_row
from kilnkeeper.notify_model import get_message as get_message  # re-export
from kilnkeeper.notify_model import list_messages as list_messages  # re-export
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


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
        if len(subject) > 300:
            raise ValidationError("message subject must be at most 300 characters")
        if len(body) > 20000:
            raise ValidationError("message body must be at most 20000 characters")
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


def deliveries(store: Store, message_id: int) -> list[dict[str, object]]:
    get_message(store, message_id)
    return [
        dict(row)
        for row in store.all(
            "SELECT id, outcome, provider, provider_ref, error, actor, created_at"
            " FROM notification_deliveries WHERE outbox_id = ? ORDER BY id",
            (message_id,),
        )
    ]


def cancel_message(store: Store, message_id: int, *, actor: str, reason: str = "") -> OutboxMessage:
    actor = require_actor(actor)
    with store.transaction():
        message = get_message(store, message_id)
        if message.status not in ("queued", "exported"):
            raise StateTransitionError(
                f"a {message.status} message cannot be cancelled",
                details={"message_id": message_id, "from": message.status},
            )
        store.execute(
            "UPDATE notification_outbox SET status = 'cancelled', updated_at = ? WHERE id = ?",
            (format_instant(now_utc()), message_id),
        )
        store.audit(
            actor=actor,
            action="notify.cancelled",
            entity="notification_outbox",
            entity_id=message_id,
            detail={"kind": message.kind, "reason": reason.strip()},
        )
        return get_message(store, message_id)


def requeue_message(
    store: Store, message_id: int, *, actor: str, force: bool = False
) -> OutboxMessage:
    actor = require_actor(actor)
    with store.transaction():
        message = get_message(store, message_id)
        if message.status != "failed":
            raise StateTransitionError(
                f"a {message.status} message cannot be requeued",
                details={"message_id": message_id, "from": message.status},
            )
        if message.attempt_count >= MAX_ATTEMPTS and not force:
            raise ConflictError(
                f"message {message_id} failed {message.attempt_count} times; requeue needs force",
                details={"message_id": message_id, "attempt_count": message.attempt_count},
            )
        store.execute(
            "UPDATE notification_outbox SET status = 'queued', updated_at = ? WHERE id = ?",
            (format_instant(now_utc()), message_id),
        )
        store.audit(
            actor=actor,
            action="notify.requeued",
            entity="notification_outbox",
            entity_id=message_id,
            detail={"kind": message.kind, "attempt_count": message.attempt_count},
        )
        return get_message(store, message_id)


def mark_delivery(
    store: Store,
    message_id: int,
    *,
    outcome: str,
    actor: str,
    provider: str = "",
    provider_ref: str = "",
    error: str = "",
    now: datetime | None = None,
) -> OutboxMessage:
    """Record an operator-asserted delivery outcome.

    Replaying mark-sent with the same provider reference is a no-op
    success, so importing an external sender's results twice is safe.
    """
    actor = require_actor(actor)
    if outcome not in ("sent", "failed"):
        raise ValidationError(f"outcome must be sent or failed, got {outcome!r}")
    if outcome == "failed" and not error.strip():
        raise ValidationError("marking a message failed needs the error")
    with store.transaction():
        message = get_message(store, message_id)
        if provider_ref:
            prior = store.one(
                "SELECT outcome FROM notification_deliveries"
                " WHERE outbox_id = ? AND provider_ref = ?",
                (message_id, provider_ref),
            )
            if prior is not None:
                if str(prior["outcome"]) == outcome:
                    return message
                raise ConflictError(
                    "provider_ref was already recorded with a different outcome",
                    details={"message_id": message_id, "provider_ref": provider_ref},
                )
        if message.status not in ("queued", "exported"):
            raise StateTransitionError(
                f"a {message.status} message cannot be marked {outcome}",
                details={"message_id": message_id, "from": message.status},
            )
        stamp = format_instant(now or now_utc())
        if message.scheduled_for is not None and stamp < message.scheduled_for:
            raise ConflictError(
                f"message {message_id} is scheduled for {message.scheduled_for}; "
                "it cannot be marked delivered before then"
            )
        store.execute(
            "INSERT INTO notification_deliveries (outbox_id, outcome, provider,"
            " provider_ref, error, actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (message_id, outcome, provider.strip(), provider_ref, error.strip(), actor, stamp),
        )
        store.execute(
            "UPDATE notification_outbox SET status = ?,"
            " sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END,"
            " attempt_count = attempt_count + 1, last_error = ?, updated_at = ?"
            " WHERE id = ?",
            (
                outcome,
                outcome,
                stamp,
                error.strip() if outcome == "failed" else "",
                stamp,
                message_id,
            ),
        )
        store.audit(
            actor=actor,
            action=f"notify.{outcome}",
            entity="notification_outbox",
            entity_id=message_id,
            detail={"kind": message.kind, "channel": message.channel, "provider": provider.strip()},
        )
        return get_message(store, message_id)
