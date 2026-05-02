"""Staff: the people who run the studio, optionally linked to members."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

ROLES = ("desk", "technician", "instructor", "manager")
STATUSES = ("active", "inactive")


@dataclass(frozen=True)
class StaffMember:
    id: int
    name: str
    member_id: int | None
    role: str
    hourly_rate_cents: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _from_row(row: sqlite3.Row) -> StaffMember:
    return StaffMember(
        id=int(row["id"]),
        name=str(row["name"]),
        member_id=row["member_id"],
        role=str(row["role"]),
        hourly_rate_cents=int(row["hourly_rate_cents"]),
        status=str(row["status"]),
    )


def get_staff(store: Store, staff_id: int) -> StaffMember:
    return _from_row(get_or_404(store, "staff", staff_id))


def list_staff(
    store: Store,
    *,
    status: str | None = None,
    role: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[StaffMember]:

    builder = ClauseBuilder().choice("status", status, STATUSES).choice("role", role, ROLES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM staff{builder.where()} ORDER BY name, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def add_staff(
    store: Store,
    *,
    name: str,
    role: str,
    hourly_rate_cents: int,
    actor: str,
    member_id: int | None = None,
) -> StaffMember:

    actor = require_actor(actor)
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError("staff need a name")
    if role not in ROLES:
        raise ValidationError(f"role must be one of {ROLES}, got {role!r}")
    if not 0 <= hourly_rate_cents <= 100_000_000:
        raise ValidationError("hourly rate must be between 0 and 100000000 cents")
    with store.transaction():
        if member_id is not None:
            get_member(store, member_id)
            clash = store.one("SELECT id FROM staff WHERE member_id = ?", (member_id,))
            if clash is not None:
                raise ConflictError(
                    f"member {member_id} is already linked to staff {int(clash['id'])}"
                )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO staff (name, member_id, role, hourly_rate_cents,"
            " created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cleaned, member_id, role, hourly_rate_cents, actor, stamp, stamp),
        )
        staff_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="staff.added",
            entity="staff",
            entity_id=staff_id,
            detail={"name": cleaned, "role": role},
        )
        return get_staff(store, staff_id)


def set_staff_status(store: Store, staff_id: int, status: str, *, actor: str) -> StaffMember:

    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        get_staff(store, staff_id)
        cancelled = 0
        if status == "inactive":
            rows = store.all(
                "SELECT id FROM staff_shifts WHERE staff_id = ?"
                " AND status = 'scheduled' AND ends_at > ? ORDER BY id",
                (staff_id, format_instant(now_utc())),
            )
            for row in rows:
                store.execute(
                    "UPDATE staff_shifts SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (format_instant(now_utc()), int(row["id"])),
                )
                store.audit(
                    actor=actor,
                    action="staff_shift.cancelled",
                    entity="staff_shift",
                    entity_id=int(row["id"]),
                    detail={"staff_id": staff_id, "reason": "staff deactivated"},
                )
            cancelled = len(rows)
        store.execute(
            "UPDATE staff SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), staff_id),
        )
        store.audit(
            actor=actor,
            action=f"staff.{status}",
            entity="staff",
            entity_id=staff_id,
            detail={"cancelled_shifts": cancelled},
        )
        return get_staff(store, staff_id)


def update_staff_rate(
    store: Store, staff_id: int, *, hourly_rate_cents: int, actor: str
) -> StaffMember:
    """Change the going rate; existing shifts keep their snapshot."""

    actor = require_actor(actor)
    if not 0 <= hourly_rate_cents <= 100_000_000:
        raise ValidationError("hourly rate must be between 0 and 100000000 cents")
    with store.transaction():
        before = get_staff(store, staff_id)
        store.execute(
            "UPDATE staff SET hourly_rate_cents = ?, updated_at = ? WHERE id = ?",
            (hourly_rate_cents, format_instant(now_utc()), staff_id),
        )
        store.audit(
            actor=actor,
            action="staff.rate_updated",
            entity="staff",
            entity_id=staff_id,
            detail={
                "from_cents": before.hourly_rate_cents,
                "to_cents": hourly_rate_cents,
            },
        )
        return get_staff(store, staff_id)


def find_staff_by_name_role(store: Store, name: str, role: str) -> StaffMember | None:
    """Identity lookup for import: case and stray spaces are not a
    new person, so ' tess ' finds 'Tess' instead of duplicating her."""
    row = store.one(
        "SELECT * FROM staff WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))"
        " AND role = ? ORDER BY id LIMIT 1",
        (name, role),
    )
    return None if row is None else _from_row(row)


def link_staff_member(
    store: Store, staff_id: int, *, member_id: int | None, actor: str
) -> StaffMember:
    """Set (or clear) the member account a staff record belongs to."""
    actor = require_actor(actor)
    with store.transaction():
        before = get_staff(store, staff_id)
        if member_id is not None:
            get_member(store, member_id)
            clash = store.one(
                "SELECT id FROM staff WHERE member_id = ? AND id != ?",
                (member_id, staff_id),
            )
            if clash is not None:
                raise ConflictError(
                    f"member {member_id} is already linked to staff {int(clash['id'])}"
                )
        store.execute(
            "UPDATE staff SET member_id = ?, updated_at = ? WHERE id = ?",
            (member_id, format_instant(now_utc()), staff_id),
        )
        store.audit(
            actor=actor,
            action="staff.member_linked",
            entity="staff",
            entity_id=staff_id,
            detail={"from_member_id": before.member_id, "to_member_id": member_id},
        )
        return get_staff(store, staff_id)
