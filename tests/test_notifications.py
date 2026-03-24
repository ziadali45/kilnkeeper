from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, StateTransitionError, ValidationError
from kilnkeeper.members import create_member, set_member_status
from kilnkeeper.notifications import (
    get_template,
    is_opted_out,
    render_template,
    reset_template,
    set_preference,
    set_template,
)
from kilnkeeper.notify_outbox import (
    cancel_message,
    deliveries,
    enqueue_message,
    mark_delivery,
    requeue_message,
)
from kilnkeeper.store import Store

ACTOR = "desk"


def _member(store: Store) -> int:
    return create_member(
        store, name="Ada", email="ada@example.org", phone="+201000000000", actor=ACTOR
    ).id


def test_template_override_reset_and_rendering_guards(memory_store: Store) -> None:
    default = get_template(memory_store, "piece_ready")
    assert default.is_default
    subject, body = render_template(
        "piece_ready",
        default.subject,
        default.body,
        {"member_name": "Ada", "piece_title": "Mug", "ready_since": "2027-05-01"},
    )
    assert "Mug" in body and subject
    with pytest.raises(ValidationError, match="plain"):
        set_template(
            memory_store,
            "piece_ready",
            channel="email",
            subject="Hi {member_name.__class__}",
            body="x",
            actor=ACTOR,
        )
    with pytest.raises(ValidationError, match="unknown template variables"):
        set_template(
            memory_store,
            "piece_ready",
            channel="email",
            subject="Hi",
            body="{secret}",
            actor=ACTOR,
        )
    with pytest.raises(ValidationError, match="missing template variables"):
        render_template("piece_ready", "Hi", "{piece_title}", {})
    set_template(
        memory_store,
        "piece_ready",
        channel="email",
        subject="Ready!",
        body="Hi {member_name}, collect it.",
        actor=ACTOR,
    )
    assert get_template(memory_store, "piece_ready").subject == "Ready!"
    assert reset_template(memory_store, "piece_ready", actor=ACTOR).is_default
    with pytest.raises(ValidationError, match="no sms template"):
        get_template(memory_store, "piece_ready", "sms")


def test_preferences_resolution(memory_store: Store) -> None:
    member_id = _member(memory_store)
    assert not is_opted_out(memory_store, member_id, "piece_ready", "email")
    set_preference(memory_store, member_id, opted_out=True, actor=ACTOR)
    assert is_opted_out(memory_store, member_id, "piece_ready", "email")
    set_preference(
        memory_store,
        member_id,
        kind="piece_ready",
        channel="email",
        opted_out=False,
        actor=ACTOR,
    )
    assert not is_opted_out(memory_store, member_id, "piece_ready", "email")
    assert is_opted_out(memory_store, member_id, "booking_reminder", "email")


def test_enqueue_dedupe_optout_and_snapshot(memory_store: Store) -> None:
    member_id = _member(memory_store)
    message = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="piece_ready",
        dedupe_key="piece:1:ready:9",
        actor=ACTOR,
        variables={"piece_title": "Mug", "piece_id": 1, "ready_since": "2027-05-01"},
    )
    assert message.created and message.recipient == "ada@example.org"
    replay = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="piece_ready",
        dedupe_key="piece:1:ready:9",
        actor=ACTOR,
        variables={"piece_title": "Other", "piece_id": 1, "ready_since": "2027-05-02"},
    )
    assert not replay.created and replay.id == message.id
    assert "Mug" in replay.body  # snapshot, not re-rendered
    set_preference(memory_store, member_id, kind="piece_ready", opted_out=True, actor=ACTOR)
    with pytest.raises(ConflictError, match="opted out"):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="piece_ready",
            dedupe_key="piece:2:ready:9",
            actor=ACTOR,
            variables={"piece_title": "Bowl", "piece_id": 2, "ready_since": "2027-05-01"},
        )
    override = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="piece_ready",
        dedupe_key="piece:2:ready:9",
        actor=ACTOR,
        variables={"piece_title": "Bowl", "piece_id": 2, "ready_since": "2027-05-01"},
        override_reason="member asked at desk",
    )
    assert override.created
    audits = memory_store.all("SELECT detail FROM audit_log WHERE action = 'notify.enqueued'")
    assert all("ada@example.org" not in str(row["detail"]) for row in audits)
    set_member_status(memory_store, member_id, "left", actor=ACTOR)
    with pytest.raises(ConflictError, match="has left"):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="booking_reminder",
            dedupe_key="booking:1",
            actor=ACTOR,
            variables={
                "resource_name": "Wheel",
                "starts_at": "x",
                "ends_at": "y",
                "booking_id": 1,
            },
        )


def test_delivery_lifecycle_and_replay(memory_store: Store) -> None:
    member_id = _member(memory_store)
    message = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="manual",
        dedupe_key="manual:1",
        actor=ACTOR,
        subject="Hello",
        body="Hi {member_name}, kiln news.",
    )
    failed = mark_delivery(
        memory_store, message.id, outcome="failed", actor=ACTOR, error="mailbox full"
    )
    assert failed.status == "failed" and failed.attempt_count == 1
    assert requeue_message(memory_store, message.id, actor=ACTOR).status == "queued"
    sent = mark_delivery(
        memory_store,
        message.id,
        outcome="sent",
        actor=ACTOR,
        provider="studio-mailer",
        provider_ref="abc-1",
    )
    assert sent.status == "sent"
    replay = mark_delivery(
        memory_store,
        message.id,
        outcome="sent",
        actor=ACTOR,
        provider="studio-mailer",
        provider_ref="abc-1",
    )
    assert replay.attempt_count == sent.attempt_count
    assert len(deliveries(memory_store, message.id)) == 2
    with pytest.raises(StateTransitionError, match="cannot be cancelled"):
        cancel_message(memory_store, message.id, actor=ACTOR)


def test_cancel_and_requeue_guards(memory_store: Store) -> None:
    member_id = _member(memory_store)
    message = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="manual",
        actor=ACTOR,
        subject="Hi",
        body="Hello {member_name}",
        dedupe_key="manual:cancel",
    )
    with pytest.raises(StateTransitionError):
        requeue_message(memory_store, message.id, actor=ACTOR)
    cancelled = cancel_message(memory_store, message.id, actor=ACTOR, reason="sent by hand")
    assert cancelled.status == "cancelled"
    with pytest.raises(StateTransitionError):
        cancel_message(memory_store, message.id, actor=ACTOR)
    with pytest.raises(StateTransitionError):
        mark_delivery(memory_store, message.id, outcome="sent", actor=ACTOR)
    other = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="manual",
        actor=ACTOR,
        subject="Hi",
        body="Hello {member_name}",
        dedupe_key="manual:fail",
    )
    with pytest.raises(ValidationError, match="needs the error"):
        mark_delivery(memory_store, other.id, outcome="failed", actor=ACTOR)
    failed = mark_delivery(
        memory_store, other.id, outcome="failed", actor=ACTOR, error="mailbox full"
    )
    assert failed.status == "failed" and failed.attempt_count == 1
    assert requeue_message(memory_store, other.id, actor=ACTOR).status == "queued"


def test_sms_needs_template_and_phone(memory_store: Store) -> None:
    from kilnkeeper.notifications import set_template

    member_id = _member(memory_store)
    with pytest.raises(ValidationError, match="no sms template"):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="piece_ready",
            channel="sms",
            actor=ACTOR,
            dedupe_key="sms:1",
            variables={
                "piece_title": "Mug",
                "piece_id": 1,
                "ready_since": "2027-05-01T09:00:00Z",
            },
        )
    set_template(
        memory_store,
        "piece_ready",
        channel="sms",
        subject="",
        body="Hi {member_name}, {piece_title} is ready.",
        actor=ACTOR,
    )
    message = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="piece_ready",
        channel="sms",
        actor=ACTOR,
        dedupe_key="sms:1",
        variables={
            "piece_title": "Mug",
            "piece_id": 1,
            "ready_since": "2027-05-01T09:00:00Z",
        },
    )
    assert message.channel == "sms"
    assert message.recipient == "+201000000000"
    assert "Mug is ready" in message.body


def test_manual_enqueue_left_member_allowed(memory_store: Store) -> None:
    member_id = _member(memory_store)
    set_member_status(memory_store, member_id, "left", actor=ACTOR)
    message = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="manual",
        actor=ACTOR,
        subject="Final statement",
        body="Hi {member_name}, your final statement.",
        dedupe_key="manual:left",
    )
    assert message.status == "queued"
    with pytest.raises(ConflictError):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="piece_ready",
            actor=ACTOR,
            dedupe_key="ready:left",
            variables={
                "piece_title": "Mug",
                "piece_id": 1,
                "ready_since": "2027-05-01T09:00:00Z",
            },
        )


def test_enqueue_unknown_kind_and_channel_refused(memory_store: Store) -> None:
    member_id = _member(memory_store)
    with pytest.raises(ValidationError):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="bogus",
            actor=ACTOR,
            dedupe_key="bogus:1",
        )
    with pytest.raises(ValidationError):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="manual",
            channel="pigeon",
            actor=ACTOR,
            dedupe_key="bogus:2",
        )


def test_enqueue_subject_body_caps(memory_store: Store) -> None:
    member_id = _member(memory_store)
    with pytest.raises(ValidationError, match="subject"):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="manual",
            dedupe_key="cap-1",
            actor=ACTOR,
            subject="x" * 301,
            body="hi",
        )
    with pytest.raises(ValidationError, match="body"):
        enqueue_message(
            memory_store,
            member_id=member_id,
            kind="manual",
            dedupe_key="cap-2",
            actor=ACTOR,
            subject="hi",
            body="x" * 20001,
        )


def test_mark_delivery_before_schedule_refused(memory_store: Store) -> None:
    from datetime import UTC, datetime, timedelta

    member_id = _member(memory_store)
    message = enqueue_message(
        memory_store,
        member_id=member_id,
        kind="manual",
        dedupe_key="sched-1",
        actor=ACTOR,
        subject="hi",
        body="hi",
        scheduled_for=datetime(2099, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(ConflictError, match="scheduled"):
        mark_delivery(memory_store, message.id, outcome="sent", actor=ACTOR)
    sent = mark_delivery(
        memory_store,
        message.id,
        outcome="sent",
        actor=ACTOR,
        now=datetime(2099, 1, 1, tzinfo=UTC) + timedelta(hours=1),
    )
    assert sent.status == "sent"
