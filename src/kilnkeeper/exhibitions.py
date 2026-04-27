"""Exhibitions: a show reserves a room window.

Draft exhibitions hold nothing; opening one commits the room for
its window against bookings, class sessions and other open shows.
Entries, judging and exhibition sales live in sibling modules.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

STATUSES = ("draft", "open", "closed", "cancelled")


@dataclass(frozen=True)
class Exhibition:
    id: int
    name: str
    room_resource_id: int
    window: Window
    entry_fee_cents: int
    commission_percent: int
    max_entries: int | None
    status: str
    cancel_reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "room_resource_id": self.room_resource_id,
            "starts_at": format_instant(self.window.start),
            "ends_at": format_instant(self.window.end),
            "entry_fee_cents": self.entry_fee_cents,
            "commission_percent": self.commission_percent,
            "max_entries": self.max_entries,
            "status": self.status,
            "cancel_reason": self.cancel_reason,
        }


def _from_row(row: sqlite3.Row) -> Exhibition:
    return Exhibition(
        id=int(row["id"]),
        name=str(row["name"]),
        room_resource_id=int(row["room_resource_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        entry_fee_cents=int(row["entry_fee_cents"]),
        commission_percent=int(row["commission_percent"]),
        max_entries=row["max_entries"],
        status=str(row["status"]),
        cancel_reason=str(row["cancel_reason"]),
    )


def get_exhibition(store: Store, exhibition_id: int) -> Exhibition:
    return _from_row(get_or_404(store, "exhibition", exhibition_id))


def list_exhibitions(
    store: Store,
    *,
    status: str | None = None,
    room_resource_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Exhibition]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    builder.eq("room_resource_id", room_resource_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM exhibitions{builder.where()} ORDER BY starts_at, id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def create_exhibition(
    store: Store,
    *,
    name: str,
    room_resource_id: int,
    window: Window,
    actor: str,
    entry_fee_cents: int = 0,
    commission_percent: int = 0,
    max_entries: int | None = None,
) -> Exhibition:
    actor = require_actor(actor)
    cleaned = name.strip()
    if not cleaned:
        raise ValidationError("an exhibition needs a name")
    if entry_fee_cents < 0:
        raise ValidationError("entry fee must not be negative")
    if not 0 <= commission_percent <= 100:
        raise ValidationError("commission percent must be between 0 and 100")
    if max_entries is not None and max_entries < 1:
        raise ValidationError("max_entries must be at least 1")
    if (window.end - window.start).days > 90:
        raise ValidationError("an exhibition cannot run over 90 days")
    with store.transaction():
        room = get_resource(store, room_resource_id)
        if room.kind != "room":
            raise ValidationError(f"resource {room_resource_id} is a {room.kind}, not a room")
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO exhibitions (name, room_resource_id, starts_at, ends_at,"
            " entry_fee_cents, commission_percent, max_entries, created_by, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned,
                room_resource_id,
                format_instant(window.start),
                format_instant(window.end),
                entry_fee_cents,
                commission_percent,
                max_entries,
                actor,
                stamp,
                stamp,
            ),
        )
        exhibition_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="exhibition.created",
            entity="exhibition",
            entity_id=exhibition_id,
            detail={"name": cleaned, "room_resource_id": room_resource_id},
        )
        return get_exhibition(store, exhibition_id)


def room_conflicts(
    store: Store,
    *,
    room_resource_id: int,
    window: Window,
    exclude_exhibition_id: int | None = None,
) -> list[str]:
    """What already commits this room in the window, in plain words."""
    start, end = format_instant(window.start), format_instant(window.end)
    conflicts: list[str] = []
    for row in store.all(
        "SELECT id FROM bookings WHERE resource_id = ? AND status = 'confirmed'"
        " AND starts_at < ? AND ? < ends_at ORDER BY id",
        (room_resource_id, end, start),
    ):
        conflicts.append(f"booking {int(row['id'])}")
    for row in store.all(
        "SELECT cs.id AS id FROM class_sessions cs"
        " JOIN class_session_resources csr ON csr.session_id = cs.id"
        " WHERE csr.resource_id = ? AND cs.status = 'scheduled'"
        " AND cs.starts_at < ? AND ? < cs.ends_at ORDER BY cs.id",
        (room_resource_id, end, start),
    ):
        conflicts.append(f"class session {int(row['id'])}")
    for row in store.all(
        "SELECT id FROM maintenance_windows WHERE resource_id = ?"
        " AND starts_at < ? AND ? < ends_at ORDER BY id",
        (room_resource_id, end, start),
    ):
        conflicts.append(f"maintenance {int(row['id'])}")
    for row in store.all(
        "SELECT id FROM waitlist_entries WHERE resource_id = ? AND status = 'offered'"
        " AND starts_at < ? AND ? < ends_at ORDER BY id",
        (room_resource_id, end, start),
    ):
        conflicts.append(f"waitlist hold {int(row['id'])}")
    for row in store.all(
        "SELECT id FROM exhibitions WHERE room_resource_id = ? AND status = 'open'"
        " AND starts_at < ? AND ? < ends_at AND id != ? ORDER BY id",
        (room_resource_id, end, start, exclude_exhibition_id or 0),
    ):
        conflicts.append(f"exhibition {int(row['id'])}")
    return conflicts


def _transition(
    store: Store, exhibition_id: int, *, actor: str, verb: str, reason: str = ""
) -> Exhibition:
    actor = require_actor(actor)
    allowed = {
        "open": ("draft", "open"),
        "close": ("open", "closed"),
        "cancel": (None, "cancelled"),
    }
    source, target = allowed[verb]
    with store.transaction():
        show = get_exhibition(store, exhibition_id)
        if verb == "cancel":
            if show.status in ("closed", "cancelled"):
                raise StateTransitionError(f"a {show.status} exhibition cannot cancel")
            if not reason.strip():
                raise ValidationError("cancelling an exhibition needs a reason")
        elif show.status != source:
            raise StateTransitionError(
                f"a {show.status} exhibition cannot {verb}",
                details={"exhibition_id": exhibition_id, "from": show.status},
            )
        if verb == "open":
            room = get_resource(store, show.room_resource_id)
            if room.status != "in_service":
                raise ConflictError(
                    f"room {room.id} is {room.status} and cannot host a show",
                    details={"exhibition_id": exhibition_id, "room_status": room.status},
                )
            conflicts = room_conflicts(
                store,
                room_resource_id=show.room_resource_id,
                window=show.window,
                exclude_exhibition_id=show.id,
            )
            if conflicts:
                raise ConflictError(
                    "room is already committed: " + ", ".join(conflicts),
                    details={"exhibition_id": exhibition_id, "conflicts": conflicts},
                )
        if verb == "close":
            # Entries that never got a place expire with the show;
            # accepted pieces stay accepted for desk return/withdraw,
            # which refunds the fee and promotes nobody (show closed).
            store.execute(
                "UPDATE exhibition_entries SET status = 'withdrawn', updated_at = ?"
                " WHERE exhibition_id = ? AND status IN ('entered', 'waitlisted')",
                (format_instant(now_utc()), exhibition_id),
            )
        if verb == "cancel":
            # Inline: exhibition_entries imports get_exhibition from
            # this module, so a top-level import would be circular.
            from kilnkeeper.exhibition_entries import (
                ExhibitionEntry,
                list_entries,
                refund_entry_fee,
            )

            # Every live entry is withdrawn and every accepted fee
            # refunded — page through all of them, never a silent cap,
            # and collect before mutating so paging stays stable.
            live: list[ExhibitionEntry] = []
            offset = 0
            while True:
                page = list_entries(store, exhibition_id=exhibition_id, limit=500, offset=offset)
                live.extend(
                    entry for entry in page if entry.status in ("entered", "accepted", "waitlisted")
                )
                if len(page) < 500:
                    break
                offset += 500
            for entry in live:
                if entry.status == "accepted":
                    refund_entry_fee(store, entry, actor=actor, reason="exhibition cancelled")
                store.execute(
                    "UPDATE exhibition_entries SET status = 'withdrawn',"
                    " updated_at = ? WHERE id = ?",
                    (format_instant(now_utc()), entry.id),
                )
        store.execute(
            "UPDATE exhibitions SET status = ?, cancel_reason = ?, updated_at = ? WHERE id = ?",
            (target, reason.strip(), format_instant(now_utc()), exhibition_id),
        )
        store.audit(
            actor=actor,
            action=f"exhibition.{target}",
            entity="exhibition",
            entity_id=exhibition_id,
            detail={"reason": reason.strip()},
        )
        return get_exhibition(store, exhibition_id)


def open_exhibition(store: Store, exhibition_id: int, *, actor: str) -> Exhibition:
    return _transition(store, exhibition_id, actor=actor, verb="open")


def close_exhibition(store: Store, exhibition_id: int, *, actor: str) -> Exhibition:
    return _transition(store, exhibition_id, actor=actor, verb="close")


def cancel_exhibition(store: Store, exhibition_id: int, *, actor: str, reason: str) -> Exhibition:
    return _transition(store, exhibition_id, actor=actor, verb="cancel", reason=reason)
