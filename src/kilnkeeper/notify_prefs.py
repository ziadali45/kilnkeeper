"""Member notification preferences and opt-out resolution.

Split from :mod:`kilnkeeper.notifications` (templates);
``notifications`` re-exports these names. Resolution order is
exact (kind, channel), then (kind, all), (all, channel), (all, all).
"""

from __future__ import annotations

from kilnkeeper.errors import ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.notifications import CHANNELS, KINDS
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def set_preference(
    store: Store,
    member_id: int,
    *,
    kind: str = "all",
    channel: str = "all",
    opted_out: bool,
    actor: str,
) -> dict[str, object]:
    actor = require_actor(actor)
    if kind not in ("all", *KINDS):
        raise ValidationError(f"kind must be 'all' or one of {KINDS}, got {kind!r}")
    if channel not in ("all", *CHANNELS):
        raise ValidationError(f"channel must be 'all' or one of {CHANNELS}, got {channel!r}")
    with store.transaction():
        get_member(store, member_id)
        store.execute(
            "INSERT INTO member_notification_preferences"
            " (member_id, kind, channel, opted_out, updated_by, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (member_id, kind, channel) DO UPDATE"
            " SET opted_out = excluded.opted_out,"
            " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
            (member_id, kind, channel, int(opted_out), actor, format_instant(now_utc())),
        )
        store.audit(
            actor=actor,
            action="notify.preference_set",
            entity="member",
            entity_id=member_id,
            detail={"kind": kind, "channel": channel, "opted_out": opted_out},
        )
    return {"member_id": member_id, "kind": kind, "channel": channel, "opted_out": opted_out}


def list_preferences(store: Store, member_id: int) -> list[dict[str, object]]:
    get_member(store, member_id)
    return [
        {
            "member_id": member_id,
            "kind": str(row["kind"]),
            "channel": str(row["channel"]),
            "opted_out": bool(row["opted_out"]),
        }
        for row in store.all(
            "SELECT kind, channel, opted_out FROM member_notification_preferences"
            " WHERE member_id = ? ORDER BY kind, channel",
            (member_id,),
        )
    ]


def is_opted_out(store: Store, member_id: int, kind: str, channel: str) -> bool:
    """Exact row, then (kind, all), (all, channel), (all, all)."""
    for scope_kind, scope_channel in (
        (kind, channel),
        (kind, "all"),
        ("all", channel),
        ("all", "all"),
    ):
        row = store.one(
            "SELECT opted_out FROM member_notification_preferences"
            " WHERE member_id = ? AND kind = ? AND channel = ?",
            (member_id, scope_kind, scope_channel),
        )
        if row is not None:
            return bool(row["opted_out"])
    return False
