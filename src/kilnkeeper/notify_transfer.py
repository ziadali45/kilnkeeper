"""Notification export and delivery-result import.

Export writes queued messages to a 0600 file for an external sender
and stamps them exported — export is not sending. Import reads the
sender's outcomes back per row; re-importing is idempotent through
provider-reference replay. Neither path touches a network.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path

from kilnkeeper.errors import ValidationError, require_actor
from kilnkeeper.exporting import escape_csv_cell, write_export_file
from kilnkeeper.notifications import CHANNELS, KINDS
from kilnkeeper.notify_outbox import mark_delivery
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

COLUMNS = (
    "dedupe_key",
    "kind",
    "channel",
    "recipient",
    "subject",
    "body",
    "scheduled_for",
    "member_id",
    "source_type",
    "source_id",
)


def export_messages(
    store: Store,
    destination: Path,
    *,
    actor: str,
    file_format: str | None = None,
    kind: str | None = None,
    channel: str | None = None,
    include_exported: bool = False,
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    actor = require_actor(actor)
    if kind is not None and kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if channel is not None and channel not in CHANNELS:
        raise ValidationError(f"channel must be one of {CHANNELS}, got {channel!r}")
    fmt = file_format or destination.suffix.lstrip(".").lower()
    if fmt not in ("csv", "json"):
        raise ValidationError(f"export format must be csv or json, got {fmt!r}")
    moment = now or now_utc()
    statuses = ("queued", "exported") if include_exported else ("queued",)
    placeholders = ", ".join("?" for _ in statuses)
    clauses = [f"status IN ({placeholders})", "(scheduled_for IS NULL OR scheduled_for <= ?)"]
    params: list[object] = [*statuses, format_instant(moment)]
    if kind is not None:
        clauses.append("kind = ?")
        params.append(kind)
    if channel is not None:
        clauses.append("channel = ?")
        params.append(channel)
    rows = store.all(
        f"SELECT id, {', '.join(COLUMNS)} FROM notification_outbox"
        f" WHERE {' AND '.join(clauses)} ORDER BY id",
        params,
    )
    messages = [{column: row[column] for column in COLUMNS} for row in rows]
    batch_id = f"batch:{format_instant(moment)}:{actor}"
    if fmt == "json":
        text = (
            json.dumps(
                {"exported_at": format_instant(moment), "batch_id": batch_id, "messages": messages},
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
    else:
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(COLUMNS))
        writer.writeheader()
        for message in messages:
            writer.writerow({column: escape_csv_cell(message[column] or "") for column in COLUMNS})
        text = buffer.getvalue()
    # File first, stamp second: a crash between leaves rows queued
    # and re-export is safe; stamping first could strand messages.
    write_export_file(destination, text, force=force)
    with store.transaction():
        for row in rows:
            store.execute(
                "UPDATE notification_outbox SET status = 'exported',"
                " exported_at = ?, export_batch_id = ?, updated_at = ? WHERE id = ?",
                (format_instant(moment), batch_id, format_instant(moment), int(row["id"])),
            )
        store.audit(
            actor=actor,
            action="notify.exported",
            entity="notification_outbox",
            entity_id=0,
            detail={"batch_id": batch_id, "count": len(rows), "format": fmt},
        )
    return {
        "exported": len(rows),
        "batch_id": batch_id,
        "format": fmt,
        "path": str(destination),
    }


def import_results(store: Store, source: Path, *, actor: str) -> dict[str, object]:
    actor = require_actor(actor)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read results file: {exc}") from exc
    reader = csv.DictReader(io.StringIO(text))
    required = {"dedupe_key", "outcome"}
    if reader.fieldnames is None or not required.issubset(set(reader.fieldnames)):
        raise ValidationError(
            "results CSV needs dedupe_key,outcome,provider,provider_ref,error columns"
        )
    sent = failed = duplicates = 0
    errors: list[dict[str, object]] = []
    for number, row in enumerate(reader, start=2):
        dedupe_key = (row.get("dedupe_key") or "").strip()
        outcome = (row.get("outcome") or "").strip()
        try:
            found = store.one(
                "SELECT id, status FROM notification_outbox WHERE dedupe_key = ?",
                (dedupe_key,),
            )
            if found is None:
                raise ValidationError(f"unknown dedupe_key {dedupe_key!r}")
            before = str(found["status"])
            message = mark_delivery(
                store,
                int(found["id"]),
                outcome=outcome,
                actor=actor,
                provider=(row.get("provider") or "").strip(),
                provider_ref=(row.get("provider_ref") or "").strip(),
                error=(row.get("error") or "").strip(),
            )
            if before == message.status:
                duplicates += 1
            elif outcome == "sent":
                sent += 1
            else:
                failed += 1
        except Exception as exc:  # per-row isolation, reported not fatal
            errors.append({"row": number, "dedupe_key": dedupe_key, "error": str(exc)})
    return {
        "sent": sent,
        "failed": failed,
        "skipped_duplicate": duplicates,
        "errors": errors,
        "_exit_status": 1 if errors else 0,
    }
