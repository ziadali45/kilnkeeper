"""Import/export file parsing: envelopes and rows, never the database.

Parsing is deliberately separated from applying rows. A malformed file is
refused whole (exit 2) before any transaction opens; a well-formed file
with bad rows is applied row by row by :mod:`kilnkeeper.importing`, where
each row failure is reported loudly instead of silently dropped.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass

from kilnkeeper.errors import UnknownFieldError, ValidationError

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


def clean_row_fields(kind: str, row: TransferRow) -> dict[str, object]:
    """Drop exported-only fields; refuse any other unknown field loudly.

    Exported files carry ``id`` and timestamps so they can be inspected,
    but identity never travels between databases. A typo'd field, on the
    other hand, must never silently drop the user's data.
    """
    unknown = sorted(set(row.fields) - set(FIELDS[kind]) - set(EXPORTED_ONLY_FIELDS))
    if unknown:
        raise UnknownFieldError(
            f"unknown fields for {kind}: {unknown}",
            details={"row": row.number, "fields": unknown},
        )
    return {name: value for name, value in row.fields.items() if name in FIELDS[kind]}


REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "members": ("name", "email"),
    "pieces": ("member_email", "title", "clay_body", "weight_grams"),
}


def parse_csv_transfer(text: str, kind: str) -> list[TransferRow]:
    """Validate a CSV header strictly and return rows by physical line.

    A UTF-8 BOM is tolerated (spreadsheet exports carry one); unknown or
    duplicated columns and missing required columns are file-level
    errors. Row numbers are physical lines (header = line 1), matching
    what the user sees in their editor.
    """
    check_kind_format(kind, "csv")
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise ValidationError("transfer file is empty")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = reader.fieldnames
    if not header:
        raise ValidationError("CSV transfer file has no header row")
    allowed = set(FIELDS[kind]) | set(EXPORTED_ONLY_FIELDS)
    unknown = [name for name in header if name not in allowed]
    if unknown:
        raise ValidationError(f"unknown CSV columns for {kind}: {unknown}")
    if len(set(header)) != len(header):
        raise ValidationError("CSV header contains duplicated columns")
    missing = [name for name in REQUIRED_FIELDS[kind] if name not in header]
    if missing:
        raise ValidationError(f"CSV header is missing required columns: {missing}")
    rows: list[TransferRow] = []
    previous_line = reader.line_num
    for raw in reader:
        start_line = previous_line + 1
        previous_line = reader.line_num
        if None in raw or any(value is None for value in raw.values()):
            raise ValidationError(f"CSV line {start_line} does not match the header width")
        if all(not str(value).strip() for value in raw.values()):
            continue
        rows.append(TransferRow(number=start_line, fields=dict(raw)))
    return rows


def parse_transfer(text: str, kind: str, file_format: str) -> list[TransferRow]:
    check_kind_format(kind, file_format)
    rows = (
        parse_json_transfer(text, kind) if file_format == "json" else parse_csv_transfer(text, kind)
    )
    if len(rows) > MAX_ROWS:
        raise ValidationError(
            f"transfer file has {len(rows)} rows; the limit is {MAX_ROWS}, split the file"
        )
    return rows
