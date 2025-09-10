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
import re
from dataclasses import dataclass
from datetime import date

from kilnkeeper.errors import UnknownFieldError, ValidationError

KINDS = ("members", "pieces", "staff")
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
STAFF_FIELDS = ("name", "role", "hourly_rate_cents", "status", "member_email")
EXPORTED_ONLY_FIELDS = ("id", "created_at", "updated_at")
FIELDS: dict[str, tuple[str, ...]] = {
    "members": MEMBER_FIELDS,
    "pieces": PIECE_FIELDS,
    "staff": STAFF_FIELDS,
}


@dataclass(frozen=True)
class TransferRow:
    """One data row: its user-visible number and raw field values."""

    number: int
    fields: dict[str, object]


ROW_STATUSES = ("created", "updated", "skipped", "error")


@dataclass(frozen=True)
class RowResult:
    """Outcome of one imported row; errors carry code and message."""

    row: int
    status: str
    record_id: int | None = None
    code: str | None = None
    message: str | None = None
    ignored_fields: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"row": self.row, "status": self.status}
        if self.record_id is not None:
            payload["id"] = self.record_id
        if self.code is not None:
            payload["code"] = self.code
        if self.message is not None:
            payload["message"] = self.message
        if self.ignored_fields:
            payload["ignored_fields"] = list(self.ignored_fields)
        return payload


@dataclass(frozen=True)
class ImportResult:
    """Whole-file outcome; exit 1 when any row errored, else 0."""

    kind: str
    rows: tuple[RowResult, ...]
    dry_run: bool = False
    atomic: bool = False

    def count(self, status: str) -> int:
        return sum(1 for row in self.rows if row.status == status)

    @property
    def exit_status(self) -> int:
        return 1 if self.count("error") else 0

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "dry_run": self.dry_run,
            "atomic": self.atomic,
            "created": self.count("created"),
            "updated": self.count("updated"),
            "skipped": self.count("skipped"),
            "failed": self.count("error"),
            "rows": [row.to_dict() for row in self.rows],
            "_exit_status": self.exit_status,
        }


def ignored_exported_fields(row: TransferRow) -> tuple[str, ...]:
    """Exported-only fields present on a row, reported not refused."""
    return tuple(name for name in EXPORTED_ONLY_FIELDS if name in row.fields)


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
    for raw in reader:
        # DictReader skips blank lines but line_num still advances past
        # them; a quoted field may itself span physical lines.
        span = 1 + sum(str(value).count("\n") for value in raw.values() if value is not None)
        start_line = reader.line_num - span + 1
        if None in raw or any(value is None for value in raw.values()):
            raise ValidationError(f"CSV line {start_line} does not match the header width")
        if all(not str(value).strip() for value in raw.values()):
            continue
        # Undo the export formula-injection prefix: one quote before
        # quote(s)+leader, so '=Eve and ''=Eve both round-trip.
        fields = {
            name: value[1:]
            if isinstance(value, str)
            and value.startswith("'")
            and value[1:].lstrip("'")[:1] in "=+-@\t\r"
            and value[1:].lstrip("'")
            else value
            for name, value in raw.items()
        }
        rows.append(TransferRow(number=start_line, fields=fields))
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


_INT_RE = re.compile(r"^-?\d+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def field_present(fields: dict[str, object], name: str) -> bool:
    """Absent, null and empty-string all mean 'not supplied'."""
    value = fields.get(name)
    return value is not None and not (isinstance(value, str) and not value.strip())


def parse_int_field(fields: dict[str, object], name: str) -> int:
    """Plain integers only: bool is not an int, '420g' and 4.5 refuse."""
    value = fields.get(name)
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"{name} must be a plain integer, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _INT_RE.match(value.strip()):
        return int(value.strip())
    raise ValidationError(f"{name} must be a plain integer, got {value!r}")


def parse_date_field(fields: dict[str, object], name: str) -> date:
    value = fields.get(name)
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValidationError(f"{name} must be a YYYY-MM-DD date, got {value!r}")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValidationError(f"{name} is not a real date: {value!r}") from exc


def parse_str_field(fields: dict[str, object], name: str, *, required: bool = False) -> str | None:
    value = fields.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValidationError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a string, got {value!r}")
    return value
