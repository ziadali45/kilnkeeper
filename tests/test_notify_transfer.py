from __future__ import annotations

import csv
import os
import stat
from pathlib import Path

import pytest

from kilnkeeper.errors import ValidationError
from kilnkeeper.members import create_member
from kilnkeeper.notify_outbox import enqueue_message, get_message
from kilnkeeper.notify_transfer import export_messages, import_results
from kilnkeeper.store import Store

ACTOR = "desk"


def _queued(store: Store, subject: str = "=2+2 formula") -> int:
    member = create_member(store, name="Ada", email="ada@example.org", actor=ACTOR)
    message = enqueue_message(
        store,
        member_id=member.id,
        kind="manual",
        channel="email",
        actor=ACTOR,
        subject=subject,
        body="Hello {member_name}",
        dedupe_key="manual:t1",
    )
    return message.id


def test_export_escapes_formulas_and_stamps(memory_store: Store, tmp_path: Path) -> None:
    message_id = _queued(memory_store)
    out = tmp_path / "out.csv"
    summary = export_messages(memory_store, out, actor=ACTOR)
    assert summary["exported"] == 1
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
    rows = list(csv.DictReader(out.read_text().splitlines()))
    assert rows[0]["subject"].startswith("'=")
    assert get_message(memory_store, message_id).status == "exported"
    again = export_messages(memory_store, tmp_path / "out2.csv", actor=ACTOR)
    assert again["exported"] == 0
    forced = export_messages(
        memory_store, tmp_path / "out3.csv", actor=ACTOR, include_exported=True
    )
    assert forced["exported"] == 1


def test_import_results_partial_and_idempotent(memory_store: Store, tmp_path: Path) -> None:
    message_id = _queued(memory_store, subject="Hello")
    export_messages(memory_store, tmp_path / "out.csv", actor=ACTOR)
    results = tmp_path / "results.csv"
    results.write_text(
        "dedupe_key,outcome,provider,provider_ref,error\n"
        "manual:t1,sent,mailer,ref-1,\n"
        "manual:missing,sent,mailer,ref-2,\n"
        "manual:t1,bogus,mailer,ref-3,\n"
    )
    summary = import_results(memory_store, results, actor=ACTOR)
    assert summary["sent"] == 1
    assert len(summary["errors"])  # type: ignore[arg-type] == 2
    assert get_message(memory_store, message_id).status == "sent"
    replay = import_results(memory_store, results, actor=ACTOR)
    assert replay["skipped_duplicate"] == 1
    assert get_message(memory_store, message_id).attempt_count == 1


def test_import_results_rejects_bad_header(memory_store: Store, tmp_path: Path) -> None:
    bad = tmp_path / "bad.csv"
    bad.write_text("key,outcome\nmanual:t1,sent\n")
    with pytest.raises(ValidationError):
        import_results(memory_store, bad, actor=ACTOR)


def test_notifications_report_counts(memory_store: Store) -> None:
    from kilnkeeper.reports.notifications import notifications_report

    _queued(memory_store, subject="Hello")
    report = notifications_report(memory_store)
    assert report["report"] == "notifications"
    counts = report["counts"]  # type: ignore[assignment]
    assert counts == [{"kind": "manual", "status": "queued", "channel": "email", "messages": 1}]
    assert report["queued_over_48h"] == 0
    assert report["failed_attempts_at_least_3"] == 0
    assert report["opt_outs"] == []


def test_export_respects_schedule_and_json(memory_store: Store, tmp_path: Path) -> None:
    import json as json_module
    from datetime import UTC, datetime, timedelta

    member = create_member(memory_store, name="Bob", email="bob@example.org", actor=ACTOR)
    enqueue_message(
        memory_store,
        member_id=member.id,
        kind="manual",
        actor=ACTOR,
        subject="Later",
        body="Hello {member_name}",
        dedupe_key="manual:later",
        scheduled_for=datetime.now(UTC) + timedelta(days=1),
    )
    out = tmp_path / "out.json"
    summary = export_messages(memory_store, out, actor=ACTOR)
    assert summary["exported"] == 0
    payload = json_module.loads(out.read_text())
    assert payload["messages"] == []
    assert payload["batch_id"].startswith("batch:")
    later = export_messages(
        memory_store,
        tmp_path / "out2.json",
        actor=ACTOR,
        now=datetime.now(UTC) + timedelta(days=2),
    )
    assert later["exported"] == 1
