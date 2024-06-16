"""Export row shaping and safe file writing.

Exports are round-trippable transfer files (see
:mod:`kilnkeeper.transfer`): members and pieces in stable order, pieces
referencing members by email and shelves by ``kind:name`` so a file
survives moving between databases. Files are PII, so they are written
``0600`` via a same-directory temp file and atomic rename.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from kilnkeeper.errors import ValidationError
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc
from kilnkeeper.transfer import FIELDS, check_kind_format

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
    raise ValidationError(f"kind must be 'members' or 'pieces', got {kind!r}")


_FORMULA_LEADERS = ("=", "+", "-", "@", "\t", "\r")


def escape_csv_cell(value: object) -> object:
    """Prefix spreadsheet-formula leaders so a name cannot execute."""
    if isinstance(value, str) and value[:1] in _FORMULA_LEADERS:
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
