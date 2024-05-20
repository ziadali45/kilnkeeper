"""Import/export file parsing: envelopes and rows, never the database.

Parsing is deliberately separated from applying rows. A malformed file is
refused whole (exit 2) before any transaction opens; a well-formed file
with bad rows is applied row by row by :mod:`kilnkeeper.importing`, where
each row failure is reported loudly instead of silently dropped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from kilnkeeper.errors import ValidationError

KINDS = ("members", "pieces")
FORMATS = ("csv", "json")
MAX_ROWS = 10_000

MEMBER_FIELDS = ("name", "email", "phone", "status", "joined_on", "notes")
PIECE_FIELDS = (
    "member_email",
    "title",
    "clay_body",
    "weight_grams",
    "shelf_units",
    "state",
    "shelf",
)
EXPORTED_ONLY_FIELDS = ("id", "created_at", "updated_at")
FIELDS: dict[str, tuple[str, ...]] = {"members": MEMBER_FIELDS, "pieces": PIECE_FIELDS}


@dataclass(frozen=True)
class TransferRow:
    """One data row: its user-visible number and raw field values."""

    number: int
    fields: dict[str, object]


def check_kind_format(kind: str, file_format: str) -> None:
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if file_format not in FORMATS:
        raise ValidationError(f"format must be one of {FORMATS}, got {file_format!r}")


def parse_json_transfer(text: str, kind: str) -> list[TransferRow]:
    """Validate the JSON envelope and return its rows.

    The envelope is versioned and self-describing; anything that is not
    exactly a ``kilnkeeper.<kind>`` version-1 document is a file-level
    error, because the file is not what it claims to be.
    """
    check_kind_format(kind, "json")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"file is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ValidationError("JSON transfer file must be an object envelope")
    allowed = {"format", "version", "exported_at", kind}
    unknown = sorted(set(document) - allowed)
    if unknown:
        raise ValidationError(f"unknown top-level keys in transfer file: {unknown}")
    if document.get("format") != f"kilnkeeper.{kind}":
        raise ValidationError(f"format must be 'kilnkeeper.{kind}', got {document.get('format')!r}")
    if document.get("version") != 1:
        raise ValidationError(f"unsupported transfer version: {document.get('version')!r}")
    raw_rows = document.get(kind)
    if not isinstance(raw_rows, list):
        raise ValidationError(f"transfer file must contain a '{kind}' list")
    rows: list[TransferRow] = []
    for index, raw in enumerate(raw_rows, start=1):
        if not isinstance(raw, dict):
            raise ValidationError(f"row {index} must be an object")
        rows.append(TransferRow(number=index, fields=dict(raw)))
    return rows
