"""Applying parsed transfer rows through the domain, row by row.

Parsing lives in :mod:`kilnkeeper.transfer`; this module never touches
files. Each row goes through the same domain functions the CLI uses, so
validation and audit rows are identical however a record arrived, with
``via: import`` and the file row number added to the audit detail.
"""

from __future__ import annotations

from kilnkeeper.errors import ConflictError, KilnkeeperError, ValidationError, require_actor
from kilnkeeper.members import (
    STATUSES,
    create_member,
    find_member_by_email,
    set_member_status,
    update_member_contact,
)
from kilnkeeper.store import Store
from kilnkeeper.transfer import (
    ImportResult,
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


class _RollbackImport(Exception):
    """Internal control flow: roll the import savepoint back."""


def import_rows(
    store: Store,
    kind: str,
    rows: list[TransferRow],
    *,
    actor: str,
    on_duplicate: str = "error",
    atomic: bool = False,
    dry_run: bool = False,
) -> ImportResult:
    """Apply rows best-effort, atomically, or as a dry run.

    Best-effort uses a savepoint per row: a failing row rolls back
    alone and is reported, neighbours still land. Atomic validates and
    applies every row inside one savepoint and rolls the whole file
    back if any row failed, so the report is complete but nothing
    persists. A dry run does the same work and always rolls back.
    """
    actor = require_actor(actor)
    if kind != "members":
        raise ValidationError(f"kind must be 'members', got {kind!r}")
    if on_duplicate not in DUPLICATE_POLICIES:
        raise ValidationError(
            f"on_duplicate must be one of {DUPLICATE_POLICIES}, got {on_duplicate!r}"
        )
    results: list[RowResult] = []
    rolled_back = False
    with store.transaction():
        try:
            with store.savepoint("import_file"):
                for row in rows:
                    try:
                        with store.savepoint("import_row"):
                            result = _apply_member_row(
                                store, row, actor=actor, on_duplicate=on_duplicate
                            )
                    except KilnkeeperError as error:
                        result = RowResult(
                            row=row.number,
                            status="error",
                            code=error.code,
                            message=str(error),
                            ignored_fields=ignored_exported_fields(row),
                        )
                    results.append(result)
                failed = any(result.status == "error" for result in results)
                if atomic and failed:
                    raise _RollbackImport
                summary = ImportResult(
                    kind=kind, rows=tuple(results), dry_run=dry_run, atomic=atomic
                )
                store.audit(
                    actor=actor,
                    action="import.completed",
                    entity="import",
                    entity_id=None,
                    detail={
                        "kind": kind,
                        "created": summary.count("created"),
                        "updated": summary.count("updated"),
                        "skipped": summary.count("skipped"),
                        "failed": summary.count("error"),
                        "dry_run": dry_run,
                        "atomic": atomic,
                    },
                )
                if dry_run:
                    raise _RollbackImport
        except _RollbackImport:
            rolled_back = True
    if atomic and rolled_back:
        results = [
            RowResult(
                row=result.row,
                status="skipped",
                message="rolled back: atomic import failed",
                ignored_fields=result.ignored_fields,
            )
            if result.status in ("created", "updated")
            else result
            for result in results
        ]
    return ImportResult(kind=kind, rows=tuple(results), dry_run=dry_run, atomic=atomic)
