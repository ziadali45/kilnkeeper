"""Bookable studio resources: wheels, kilns, shelves, tables and rooms.

Capacity means different things per kind and the domain says so plainly:
a wheel seats one potter, a shelf holds ``capacity`` pieces, a kiln holds
``capacity`` shelf-units per load. Kilns additionally declare the maximum
temperature they can safely reach; firing programs are checked against it
before a load is accepted. Setup/cleanup buffers widen every booking so
the next member does not inherit a dirty wheel.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

KINDS = ("wheel", "kiln", "shelf", "table", "room")
STATUSES = ("in_service", "out_of_service", "retired")


@dataclass(frozen=True)
class Resource:
    id: int
    kind: str
    name: str
    capacity: int
    max_temp_c: int | None
    hourly_rate_cents: int
    setup_minutes: int
    cleanup_minutes: int
    status: str

    @property
    def is_bookable(self) -> bool:
        return self.status == "in_service"

    def buffered(self, window: Window) -> Window:
        return window.with_buffer(
            before=timedelta(minutes=self.setup_minutes),
            after=timedelta(minutes=self.cleanup_minutes),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "capacity": self.capacity,
            "max_temp_c": self.max_temp_c,
            "hourly_rate_cents": self.hourly_rate_cents,
            "setup_minutes": self.setup_minutes,
            "cleanup_minutes": self.cleanup_minutes,
            "status": self.status,
        }


@dataclass(frozen=True)
class MaintenanceWindow:
    id: int
    resource_id: int
    window: Window
    reason: str
    created_by: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "resource_id": self.resource_id,
            "window": self.window.to_dict(),
            "reason": self.reason,
            "created_by": self.created_by,
        }


def _from_row(row: sqlite3.Row) -> Resource:
    return Resource(
        id=int(row["id"]),
        kind=str(row["kind"]),
        name=str(row["name"]),
        capacity=int(row["capacity"]),
        max_temp_c=row["max_temp_c"],
        hourly_rate_cents=int(row["hourly_rate_cents"]),
        setup_minutes=int(row["setup_minutes"]),
        cleanup_minutes=int(row["cleanup_minutes"]),
        status=str(row["status"]),
    )


def get_resource(store: Store, resource_id: int) -> Resource:
    row = store.one("SELECT * FROM resources WHERE id = ?", (resource_id,))
    if row is None:
        raise NotFoundError(
            f"no resource with id {resource_id}", details={"resource_id": resource_id}
        )
    return _from_row(row)


def create_resource(
    store: Store,
    *,
    kind: str,
    name: str,
    actor: str,
    capacity: int = 1,
    max_temp_c: int | None = None,
    hourly_rate_cents: int = 0,
    setup_minutes: int = 0,
    cleanup_minutes: int = 0,
) -> Resource:
    actor = require_actor(actor)
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError("resource name must not be blank")
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    if kind == "wheel" and capacity != 1:
        raise ValidationError("a wheel seats exactly one potter; capacity must be 1")
    if kind == "kiln" and max_temp_c is None:
        raise ValidationError("a kiln must declare its maximum temperature in Celsius")
    if kind != "kiln" and max_temp_c is not None:
        raise ValidationError("only kilns declare a maximum temperature")
    if max_temp_c is not None and not 1 <= max_temp_c <= 2000:
        raise ValidationError("max_temp_c must be between 1 and 2000")
    if capacity > 100_000:
        raise ValidationError("capacity must be at most 100000")
    if hourly_rate_cents < 0 or setup_minutes < 0 or cleanup_minutes < 0:
        raise ValidationError("rates and buffers must not be negative")
    if hourly_rate_cents > 100_000_000:
        raise ValidationError("hourly rate is implausibly large")
    if setup_minutes > 7 * 24 * 60 or cleanup_minutes > 7 * 24 * 60:
        raise ValidationError("setup/cleanup buffers must be at most one week")
    stamp = format_instant(now_utc())
    with store.transaction():
        clash = store.one("SELECT id FROM resources WHERE kind = ? AND name = ?", (kind, cleaned))
        if clash is not None:
            raise ConflictError(
                f"a {kind} named {cleaned!r} already exists",
                details={"resource_id": int(clash["id"])},
            )
        cursor = store.execute(
            "INSERT INTO resources (kind, name, capacity, max_temp_c, hourly_rate_cents,"
            " setup_minutes, cleanup_minutes, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'in_service', ?, ?)",
            (
                kind,
                cleaned,
                capacity,
                max_temp_c,
                hourly_rate_cents,
                setup_minutes,
                cleanup_minutes,
                stamp,
                stamp,
            ),
        )
        resource_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="resource.created",
            entity="resource",
            entity_id=resource_id,
            detail={"kind": kind, "name": cleaned},
        )
        return get_resource(store, resource_id)


def set_resource_status(store: Store, resource_id: int, status: str, *, actor: str) -> Resource:
    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        resource = get_resource(store, resource_id)
        if resource.status == "retired" and status != "retired":
            raise ConflictError("a retired resource cannot return to service")
        store.execute(
            "UPDATE resources SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), resource_id),
        )
        store.audit(
            actor=actor,
            action="resource.status_changed",
            entity="resource",
            entity_id=resource_id,
            detail={"from": resource.status, "to": status},
        )
        return get_resource(store, resource_id)


def list_resources(
    store: Store, *, kind: str | None = None, status: str | None = None
) -> list[Resource]:
    clauses: list[str] = []
    params: list[object] = []
    if kind is not None:
        if kind not in KINDS:
            raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
        clauses.append("kind = ?")
        params.append(kind)
    if status is not None:
        if status not in STATUSES:
            raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
        clauses.append("status = ?")
        params.append(status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM resources{where} ORDER BY kind, name COLLATE NOCASE, id"
    rows = store.all(sql, params)
    return [_from_row(row) for row in rows]


def add_maintenance(
    store: Store, resource_id: int, window: Window, *, reason: str, actor: str
) -> MaintenanceWindow:
    actor = require_actor(actor)
    cleaned = reason.strip()
    if not cleaned:
        raise ValidationError("a maintenance window needs a reason")
    with store.transaction():
        get_resource(store, resource_id)
        cursor = store.execute(
            "INSERT INTO maintenance_windows"
            " (resource_id, starts_at, ends_at, reason, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                resource_id,
                format_instant(window.start),
                format_instant(window.end),
                cleaned,
                actor,
                format_instant(now_utc()),
            ),
        )
        maintenance_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="resource.maintenance_added",
            entity="resource",
            entity_id=resource_id,
            detail={"maintenance_id": maintenance_id, "reason": cleaned},
        )
    return MaintenanceWindow(maintenance_id, resource_id, window, cleaned, actor)


def maintenance_overlapping(
    store: Store, resource_id: int, window: Window
) -> list[MaintenanceWindow]:
    rows = store.all(
        "SELECT * FROM maintenance_windows WHERE resource_id = ?"
        " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
        (resource_id, format_instant(window.end), format_instant(window.start)),
    )
    return [
        MaintenanceWindow(
            id=int(row["id"]),
            resource_id=int(row["resource_id"]),
            window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
            reason=str(row["reason"]),
            created_by=str(row["created_by"]),
        )
        for row in rows
    ]
