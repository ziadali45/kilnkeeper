"""Export row shaping and safe file writing.

Exports are round-trippable transfer files (see
:mod:`kilnkeeper.transfer`): members and pieces in stable order, pieces
referencing members by email and shelves by ``kind:name`` so a file
survives moving between databases. Files are PII, so they are written
``0600`` via a same-directory temp file and atomic rename.
"""

from __future__ import annotations

from kilnkeeper.errors import ValidationError
from kilnkeeper.store import Store
from kilnkeeper.transfer import FIELDS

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
