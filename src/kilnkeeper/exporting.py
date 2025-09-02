"""Export row shaping and safe file writing.

Exports are round-trippable transfer files (see
:mod:`kilnkeeper.transfer`): members, pieces and staff in stable order, pieces
referencing members by email and shelves by ``kind:name`` so a file
survives moving between databases. Files are PII, so they are written
``0600`` via a same-directory temp file and atomic rename.
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from kilnkeeper.errors import ConflictError, EnvironmentError_, ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc
from kilnkeeper.transfer import FIELDS, MAX_ROWS, check_kind_format

EXPORT_COLUMNS: dict[str, tuple[str, ...]] = {
    kind: (*fields, "id", "created_at", "updated_at") for kind, fields in FIELDS.items()
}


def export_rows(store: Store, kind: str) -> list[dict[str, object]]:
    """Shape export rows in stable order (members by email)."""
    if kind == "members":
        rows = store.all(
            "SELECT name, email, phone, status, joined_on, notes, id, created_at, updated_at"
            " FROM members ORDER BY email, id"
        )
        return [dict(row) for row in rows]
    if kind == "pieces":
        rows = store.all(
            "SELECT m.email AS member_email, p.title, p.clay_body, p.weight_grams,"
            " p.shelf_units, p.state,"
            " CASE WHEN r.id IS NULL THEN NULL ELSE r.kind || ':' || r.name END AS shelf,"
            " p.id, p.created_at, p.updated_at"
            " FROM pieces p JOIN members m ON m.id = p.member_id"
            " LEFT JOIN resources r ON r.id = p.shelf_resource_id"
            " ORDER BY m.email, p.id"
        )
        return [dict(row) for row in rows]
    if kind == "staff":
        rows = store.all(
            "SELECT s.name, s.role, s.hourly_rate_cents, s.status,"
            " m.email AS member_email, s.id, s.created_at, s.updated_at"
            " FROM staff s LEFT JOIN members m ON m.id = s.member_id"
            " ORDER BY s.name, s.role, s.id"
        )
        return [dict(row) for row in rows]
    raise ValidationError(f"kind must be 'members', 'pieces' or 'staff', got {kind!r}")


_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r")


def escape_csv_cell(value: object) -> object:
    """Prefix spreadsheet-formula leaders so a name cannot execute.

    Values already starting with quote(s) plus a leader are escaped
    too, so the import unescape (strip one quote) is lossless for a
    member actually named ``'=Eve``.
    """
    if isinstance(value, str):
        stripped = value.lstrip("'")
        if stripped[:1] in _FORMULA_LEADERS:
            return "'" + value
    return value


def render_export(
    kind: str,
    rows: list[dict[str, object]],
    file_format: str,
    *,
    exported_at: datetime | None = None,
) -> str:
    """Render rows as a versioned JSON envelope or strict CSV."""
    check_kind_format(kind, file_format)
    if len(rows) > MAX_ROWS:
        raise ValidationError(
            f"export has {len(rows)} rows; import accepts at most {MAX_ROWS},"
            " split the export before writing an unimportable file",
            details={"rows": len(rows), "limit": MAX_ROWS},
        )
    if file_format == "json":
        document = {
            "format": f"kilnkeeper.{kind}",
            "version": 1,
            "exported_at": format_instant(exported_at or now_utc()),
            kind: rows,
        }
        return json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(EXPORT_COLUMNS[kind]), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                name: "" if row.get(name) is None else escape_csv_cell(row.get(name))
                for name in EXPORT_COLUMNS[kind]
            }
        )
    return buffer.getvalue()


def infer_format(destination: str, file_format: str | None) -> str:
    """Explicit format wins; otherwise infer from the extension."""
    if file_format is not None:
        check_kind_format("members", file_format)
        return file_format
    suffix = Path(destination).suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix == ".csv":
        return "csv"
    raise ValidationError(
        "cannot infer export format from the destination name; pass --format csv or json"
    )


def write_export_file(destination: Path, text: str, *, force: bool = False) -> None:
    """Write ``0600`` via same-directory temp file and atomic rename."""
    if destination.exists() and not force:
        raise ConflictError(
            f"{destination} already exists; pass --force to overwrite it",
            details={"destination": destination.name},
        )
    try:
        handle, temp_name = tempfile.mkstemp(
            dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp"
        )
    except OSError as exc:
        raise EnvironmentError_(f"cannot write export file: {exc}") from exc
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temp_path.chmod(0o600)
        os.replace(temp_path, destination)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise EnvironmentError_(f"cannot write export file: {exc}") from exc


def export_records(
    store: Store,
    kind: str,
    *,
    destination: str,
    actor: str,
    file_format: str | None = None,
    force: bool = False,
) -> dict[str, object]:
    """Export members/pieces/staff to a file or stdout payload, audited."""
    actor = require_actor(actor)
    resolved = infer_format(destination, file_format)
    if destination != "-" and str(store.path) != ":memory:":
        # Writing the export over the live database would replace it
        # with CSV/JSON and the audit insert would fail afterwards,
        # too late to un-replace the file. Refuse before writing.
        target = Path(destination)
        if target.resolve() == store.path.resolve() or (
            target.exists() and store.path.exists() and target.samefile(store.path)
        ):
            raise ValidationError(
                "export destination is the database itself; choose another path",
                details={"destination": target.name},
            )
    with store.transaction():
        rows = export_rows(store, kind)
        text = render_export(kind, rows, resolved)
        if destination != "-":
            write_export_file(Path(destination), text, force=force)
        store.audit(
            actor=actor,
            action="export.completed",
            entity="export",
            entity_id=None,
            detail={
                "kind": kind,
                "rows": len(rows),
                "format": resolved,
                "destination": "stdout" if destination == "-" else Path(destination).name,
            },
        )
    payload: dict[str, object] = {
        "kind": kind,
        "format": resolved,
        "rows": len(rows),
        "destination": destination,
    }
    if destination == "-":
        payload["_stdout"] = text
    return payload
