"""Applying parsed transfer rows through the domain, row by row.

Parsing lives in :mod:`kilnkeeper.transfer`; this module never touches
files. Each row goes through the same domain functions the CLI uses, so
validation and audit rows are identical however a record arrived, with
``via: import`` and the file row number added to the audit detail.
"""

from __future__ import annotations

from kilnkeeper.errors import (
    ConflictError,
    KilnkeeperError,
    NotFoundError,
    ValidationError,
    require_actor,
)
from kilnkeeper.members import (
    STATUSES,
    create_member,
    find_member_by_email,
    set_member_status,
    update_member_contact,
)
from kilnkeeper.pieces import create_piece
from kilnkeeper.resources import find_resource_by_kind_name
from kilnkeeper.staff import ROLES as STAFF_ROLES
from kilnkeeper.staff import STATUSES as STAFF_STATUSES
from kilnkeeper.staff import (
    add_staff,
    find_staff_by_name_role,
    link_staff_member,
    set_staff_status,
    update_staff_rate,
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
    parse_int_field,
    parse_str_field,
)

DUPLICATE_POLICIES = ("error", "skip", "update")
# Pieces have no natural key, so "update" is meaningless for them; an
# exact-match duplicate is an error, a skip, or explicitly allowed.
PIECE_DUPLICATE_POLICIES = ("error", "skip", "allow")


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
        # Update never touches email or joined_on; a differing
        # joined_on is reported ignored, absent optional fields keep
        # their current values, and an explicitly empty phone clears.
        if field_present(fields, "joined_on"):
            joined = parse_date_field(fields, "joined_on").isoformat()
            if joined != existing.joined_on:
                ignored = (*ignored, "joined_on")
        phone = parse_str_field(fields, "phone") or "" if "phone" in fields else existing.phone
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


def _resolve_shelf(store: Store, fields: dict[str, object], row: TransferRow) -> int | None:
    shelf = parse_str_field(fields, "shelf")
    if shelf is None:
        return None
    kind, separator, name = shelf.partition(":")
    if not separator or not name.strip():
        raise ValidationError(
            f"shelf must be identified as kind:name, got {shelf!r}",
            details={"row": row.number, "shelf": shelf},
        )
    if kind != "shelf":
        raise ValidationError(
            f"a piece can only be shelved on a shelf resource, got {shelf!r}",
            details={"row": row.number, "shelf": shelf},
        )
    resource = find_resource_by_kind_name(store, kind, name.strip())
    if resource is None:
        raise NotFoundError(
            f"no shelf resource named {name.strip()!r}",
            details={"row": row.number, "shelf": shelf},
        )
    return resource.id


def _apply_piece_row(
    store: Store, row: TransferRow, *, actor: str, on_duplicate: str = "error"
) -> RowResult:
    fields = clean_row_fields("pieces", row)
    member_email = parse_str_field(fields, "member_email", required=True)
    title = parse_str_field(fields, "title", required=True)
    clay_body = parse_str_field(fields, "clay_body", required=True)
    assert member_email is not None and title is not None and clay_body is not None
    member = find_member_by_email(store, member_email)
    if member is None:
        raise NotFoundError(
            f"no member with email {member_email}",
            details={"row": row.number, "member_email": member_email},
        )
    state = parse_str_field(fields, "state") or "thrown"
    weight_grams = parse_int_field(fields, "weight_grams")
    shelf_units = (
        parse_int_field(fields, "shelf_units") if field_present(fields, "shelf_units") else 1
    )
    shelf_resource_id = _resolve_shelf(store, fields, row)
    if on_duplicate != "allow":
        # Re-importing the same file must not silently double shelf
        # stock: an exact match on every imported field is a duplicate.
        existing = store.one(
            "SELECT id FROM pieces WHERE member_id = ? AND title = ? AND clay_body = ?"
            " AND weight_grams = ? AND shelf_units = ? AND state = ?"
            " AND shelf_resource_id IS ? ORDER BY id LIMIT 1",
            (
                member.id,
                " ".join(title.split()),
                " ".join(clay_body.split()),
                weight_grams,
                shelf_units,
                state,
                shelf_resource_id,
            ),
        )
        if existing is not None:
            if on_duplicate == "skip":
                return RowResult(
                    row=row.number,
                    status="skipped",
                    record_id=int(existing["id"]),
                    ignored_fields=ignored_exported_fields(row),
                )
            raise ConflictError(
                f"an identical piece already exists for {member_email}: {title!r}"
                " (pass --on-duplicate skip or allow to proceed)",
                details={"piece_id": int(existing["id"]), "row": row.number},
            )
    piece = create_piece(
        store,
        member_id=member.id,
        title=title,
        clay_body=clay_body,
        weight_grams=weight_grams,
        actor=actor,
        shelf_units=shelf_units,
        shelf_resource_id=shelf_resource_id,
        initial_state=state,
        event_note="imported" if state != "thrown" else "",
        audit_detail={"via": "import", "row": row.number},
        allow_left_member=True,
    )
    return RowResult(
        row=row.number,
        status="created",
        record_id=piece.id,
        ignored_fields=ignored_exported_fields(row),
    )


class _RollbackImport(Exception):
    """Internal control flow: roll the import savepoint back."""


def _apply_staff_row(store: Store, row: TransferRow, *, actor: str, on_duplicate: str) -> RowResult:
    fields = clean_row_fields("staff", row)
    ignored = ignored_exported_fields(row)
    name = parse_str_field(fields, "name", required=True)
    role = parse_str_field(fields, "role", required=True)
    assert name is not None and role is not None
    if role not in STAFF_ROLES:
        raise ValidationError(f"role must be one of {STAFF_ROLES}, got {role!r}")
    rate = parse_int_field(fields, "hourly_rate_cents")
    status = parse_str_field(fields, "status") or "active"
    if status not in STAFF_STATUSES:
        raise ValidationError(f"status must be one of {STAFF_STATUSES}, got {status!r}")
    member_email = parse_str_field(fields, "member_email")
    member_id = None
    if member_email:
        member = find_member_by_email(store, member_email)
        if member is None:
            raise ValidationError(f"no member with email {member_email}")
        member_id = member.id
    existing = find_staff_by_name_role(store, name, role)
    if existing is not None:
        if on_duplicate == "skip":
            return RowResult(
                row=row.number, status="skipped", record_id=existing.id, ignored_fields=ignored
            )
        if on_duplicate == "error":
            raise ConflictError(
                f"staff {name!r} ({role}) already exists",
                details={"staff_id": existing.id, "row": row.number},
            )
        if rate != existing.hourly_rate_cents:
            update_staff_rate(store, existing.id, hourly_rate_cents=rate, actor=actor)
        if member_email and member_id != existing.member_id:
            # An update row carrying member_email relinks the record;
            # it must not be silently dropped.
            link_staff_member(store, existing.id, member_id=member_id, actor=actor)
        if status != existing.status:
            set_staff_status(store, existing.id, status, actor=actor)
        return RowResult(
            row=row.number, status="updated", record_id=existing.id, ignored_fields=ignored
        )
    created = add_staff(
        store, name=name, role=role, hourly_rate_cents=rate, actor=actor, member_id=member_id
    )
    if status != "active":
        created = set_staff_status(store, created.id, status, actor=actor)
    return RowResult(row=row.number, status="created", record_id=created.id, ignored_fields=ignored)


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
    if kind not in ("members", "pieces", "staff"):
        raise ValidationError(f"kind must be 'members', 'pieces' or 'staff', got {kind!r}")
    allowed = PIECE_DUPLICATE_POLICIES if kind == "pieces" else DUPLICATE_POLICIES
    if on_duplicate not in allowed:
        raise ValidationError(f"on_duplicate must be one of {allowed}, got {on_duplicate!r}")
    results: list[RowResult] = []
    rolled_back = False
    with store.transaction():
        try:
            with store.savepoint("import_file"):
                for row in rows:
                    try:
                        with store.savepoint("import_row"):
                            if kind == "members":
                                result = _apply_member_row(
                                    store, row, actor=actor, on_duplicate=on_duplicate
                                )
                            elif kind == "staff":
                                result = _apply_staff_row(
                                    store, row, actor=actor, on_duplicate=on_duplicate
                                )
                            else:
                                result = _apply_piece_row(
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
                if (atomic and failed) or dry_run:
                    raise _RollbackImport
        except _RollbackImport:
            rolled_back = True
        summary = ImportResult(kind=kind, rows=tuple(results), dry_run=dry_run, atomic=atomic)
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
                "rolled_back": rolled_back,
            },
        )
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
