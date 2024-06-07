"""Applying parsed transfer rows through the domain, row by row.

Parsing lives in :mod:`kilnkeeper.transfer`; this module never touches
files. Each row goes through the same domain functions the CLI uses, so
validation and audit rows are identical however a record arrived, with
``via: import`` and the file row number added to the audit detail.
"""

from __future__ import annotations

from kilnkeeper.errors import ConflictError, ValidationError
from kilnkeeper.members import (
    STATUSES,
    create_member,
    find_member_by_email,
    set_member_status,
    update_member_contact,
)
from kilnkeeper.store import Store
from kilnkeeper.transfer import (
    RowResult,
    TransferRow,
    clean_row_fields,
    field_present,
    ignored_exported_fields,
    parse_date_field,
    parse_str_field,
)

DUPLICATE_POLICIES = ("error", "skip", "update")


def _apply_member_row(
    store: Store, row: TransferRow, *, actor: str, on_duplicate: str
) -> RowResult:
    fields = clean_row_fields("members", row)
    ignored = ignored_exported_fields(row)
    name = parse_str_field(fields, "name", required=True)
    email = parse_str_field(fields, "email", required=True)
    assert name is not None and email is not None
    status = parse_str_field(fields, "status") or "active"
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    detail: dict[str, object] = {"via": "import", "row": row.number}
    existing = find_member_by_email(store, email)
    if existing is not None:
        if on_duplicate == "skip":
            return RowResult(
                row=row.number, status="skipped", record_id=existing.id, ignored_fields=ignored
            )
        if on_duplicate == "error":
            raise ConflictError(
                f"a member with email {existing.email} already exists",
                details={"member_id": existing.id, "row": row.number},
            )
        # Update never touches email or joined_on; absent optional
        # fields keep their current values instead of being erased.
        phone = (
            parse_str_field(fields, "phone") if field_present(fields, "phone") else existing.phone
        )
        notes = (parse_str_field(fields, "notes") or "") if "notes" in fields else existing.notes
        update_member_contact(
            store,
            existing.id,
            actor=actor,
            name=name,
            phone=phone,
            notes=notes,
            audit_detail=detail,
        )
        if status != existing.status:
            set_member_status(store, existing.id, status, actor=actor, audit_detail=detail)
        return RowResult(
            row=row.number, status="updated", record_id=existing.id, ignored_fields=ignored
        )
    member = create_member(
        store,
        name=name,
        email=email,
        actor=actor,
        phone=parse_str_field(fields, "phone"),
        joined_on=parse_date_field(fields, "joined_on")
        if field_present(fields, "joined_on")
        else None,
        notes=parse_str_field(fields, "notes") or "",
        audit_detail=detail,
    )
    if status != "active":
        member = set_member_status(store, member.id, status, actor=actor, audit_detail=detail)
    return RowResult(row=row.number, status="created", record_id=member.id, ignored_fields=ignored)
