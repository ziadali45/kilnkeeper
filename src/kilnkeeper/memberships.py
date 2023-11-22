"""Membership periods and their allowance ledger.

A period is one member's purchased term ``[starts_at, ends_at)`` with the
plan terms snapshotted at sale time. Included wheel minutes and firing
units are not counters on the period row: they are an append-only event
ledger (grant / consume / release / adjust), exactly like money in
:mod:`kilnkeeper.billing`, so the remaining allowance is always derived
and every consumption points at the booking or load item that caused it.
Consumption and release are idempotent per source — a retried booking
cancel cannot release the same minutes twice.

Coverage is judged at the booking or load start, not at creation time,
and a period frozen at that instant does not cover. Partial coverage is
normal: pricing covers what the allowance can and charges the remainder.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.members import get_member
from kilnkeeper.membership_plans import get_plan
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc, parse_instant

ALLOWANCES = ("wheel_minutes", "firing_units")
PERIOD_STATUSES = ("active", "cancelled")


def _second_precision(instant: datetime) -> datetime:
    """Stored instants carry whole seconds; normalise before comparing."""
    if instant.tzinfo is None:
        raise ValidationError("membership instants must be timezone-aware")
    return parse_instant(format_instant(instant))


@dataclass(frozen=True)
class MembershipPeriod:
    id: int
    member_id: int
    plan_id: int
    price_cents: int
    period_days: int
    included_wheel_minutes: int
    included_firing_units: int
    max_freeze_days: int
    window: Window
    status: str
    cancelled_at: str | None
    cancel_reason: str | None
    created_by: str

    def grant_for(self, allowance: str) -> int:
        if allowance == "wheel_minutes":
            return self.included_wheel_minutes
        if allowance == "firing_units":
            return self.included_firing_units
        raise ValidationError(f"allowance must be one of {ALLOWANCES}, got {allowance!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "member_id": self.member_id,
            "plan_id": self.plan_id,
            "price_cents": self.price_cents,
            "period_days": self.period_days,
            "included_wheel_minutes": self.included_wheel_minutes,
            "included_firing_units": self.included_firing_units,
            "max_freeze_days": self.max_freeze_days,
            "window": self.window.to_dict(),
            "status": self.status,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
            "created_by": self.created_by,
        }


@dataclass(frozen=True)
class MembershipFreeze:
    id: int
    period_id: int
    window: Window
    reason: str
    created_by: str
    lifted_at: str | None

    @property
    def effective_end(self) -> datetime:
        """When the freeze actually stops applying (early lift truncates it)."""
        if self.lifted_at is None:
            return self.window.end
        return min(self.window.end, parse_instant(self.lifted_at))

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "period_id": self.period_id,
            "window": self.window.to_dict(),
            "reason": self.reason,
            "created_by": self.created_by,
            "lifted_at": self.lifted_at,
        }


@dataclass(frozen=True)
class AllowanceEvent:
    id: int
    period_id: int
    allowance: str
    kind: str
    amount: int
    source_type: str | None
    source_id: int | None
    note: str
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "period_id": self.period_id,
            "allowance": self.allowance,
            "kind": self.kind,
            "amount": self.amount,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "note": self.note,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


def period_from_row(row: sqlite3.Row) -> MembershipPeriod:
    return MembershipPeriod(
        id=int(row["id"]),
        member_id=int(row["member_id"]),
        plan_id=int(row["plan_id"]),
        price_cents=int(row["price_cents"]),
        period_days=int(row["period_days"]),
        included_wheel_minutes=int(row["included_wheel_minutes"]),
        included_firing_units=int(row["included_firing_units"]),
        max_freeze_days=int(row["max_freeze_days"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        status=str(row["status"]),
        cancelled_at=row["cancelled_at"],
        cancel_reason=row["cancel_reason"],
        created_by=str(row["created_by"]),
    )


def freeze_from_row(row: sqlite3.Row) -> MembershipFreeze:
    return MembershipFreeze(
        id=int(row["id"]),
        period_id=int(row["period_id"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        reason=str(row["reason"]),
        created_by=str(row["created_by"]),
        lifted_at=row["lifted_at"],
    )


def get_period(store: Store, period_id: int) -> MembershipPeriod:
    row = store.one("SELECT * FROM membership_periods WHERE id = ?", (period_id,))
    if row is None:
        raise NotFoundError(
            f"no membership period with id {period_id}", details={"period_id": period_id}
        )
    return period_from_row(row)


def list_freezes(store: Store, period_id: int) -> list[MembershipFreeze]:
    get_period(store, period_id)
    rows = store.all(
        "SELECT * FROM membership_freezes WHERE period_id = ? ORDER BY starts_at, id",
        (period_id,),
    )
    return [freeze_from_row(row) for row in rows]


def _record_event(
    store: Store,
    *,
    period_id: int,
    allowance: str,
    kind: str,
    amount: int,
    actor: str,
    source_type: str | None = None,
    source_id: int | None = None,
    note: str = "",
) -> AllowanceEvent:
    if allowance not in ALLOWANCES:
        raise ValidationError(f"allowance must be one of {ALLOWANCES}, got {allowance!r}")
    if amount == 0:
        raise ValidationError("an allowance event of zero explains nothing; skip it")
    if source_type is not None and source_id is not None:
        existing = store.one(
            "SELECT * FROM allowance_events WHERE source_type = ? AND source_id = ?"
            " AND allowance = ? AND kind = ?",
            (source_type, source_id, allowance, kind),
        )
        if existing is not None:
            if int(existing["amount"]) != amount or int(existing["period_id"]) != period_id:
                raise ConflictError(
                    "allowance source already recorded with different terms",
                    details={"event_id": int(existing["id"])},
                )
            return _event_from_row(existing)
    cursor = store.execute(
        "INSERT INTO allowance_events (period_id, allowance, kind, amount, source_type,"
        " source_id, note, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            period_id,
            allowance,
            kind,
            amount,
            source_type,
            source_id,
            note.strip(),
            actor,
            format_instant(now_utc()),
        ),
    )
    event_id = int(cursor.lastrowid or 0)
    row = store.one("SELECT * FROM allowance_events WHERE id = ?", (event_id,))
    assert row is not None  # just inserted in this transaction
    return _event_from_row(row)


def _event_from_row(row: sqlite3.Row) -> AllowanceEvent:
    return AllowanceEvent(
        id=int(row["id"]),
        period_id=int(row["period_id"]),
        allowance=str(row["allowance"]),
        kind=str(row["kind"]),
        amount=int(row["amount"]),
        source_type=row["source_type"],
        source_id=row["source_id"],
        note=str(row["note"]),
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
    )


def allowance_balance(store: Store, period_id: int, allowance: str) -> int:
    """Remaining allowance, derived from the event ledger."""
    if allowance not in ALLOWANCES:
        raise ValidationError(f"allowance must be one of {ALLOWANCES}, got {allowance!r}")
    total = store.scalar(
        "SELECT COALESCE(SUM(amount), 0) FROM allowance_events"
        " WHERE period_id = ? AND allowance = ?",
        (period_id, allowance),
    )
    return total if isinstance(total, int) else 0


def allowance_events(store: Store, period_id: int) -> list[AllowanceEvent]:
    get_period(store, period_id)
    rows = store.all("SELECT * FROM allowance_events WHERE period_id = ? ORDER BY id", (period_id,))
    return [_event_from_row(row) for row in rows]


def consume_allowance(
    store: Store,
    *,
    period_id: int,
    allowance: str,
    amount: int,
    source_type: str,
    source_id: int,
    actor: str,
) -> AllowanceEvent:
    """Record consumption of ``amount`` units; idempotent per source."""
    if amount <= 0:
        raise ValidationError("consumption amount must be greater than zero")
    return _record_event(
        store,
        period_id=period_id,
        allowance=allowance,
        kind="consume",
        amount=-amount,
        actor=actor,
        source_type=source_type,
        source_id=source_id,
    )


def release_allowance(
    store: Store,
    *,
    allowance: str,
    source_type: str,
    source_id: int,
    actor: str,
) -> AllowanceEvent | None:
    """Hand back a source's consumption; ``None`` when nothing was consumed."""
    consume = store.one(
        "SELECT * FROM allowance_events WHERE source_type = ? AND source_id = ?"
        " AND allowance = ? AND kind = 'consume'",
        (source_type, source_id, allowance),
    )
    if consume is None:
        return None
    return _record_event(
        store,
        period_id=int(consume["period_id"]),
        allowance=allowance,
        kind="release",
        amount=-int(consume["amount"]),
        actor=actor,
        source_type=source_type,
        source_id=source_id,
    )


def adjust_allowance(
    store: Store, *, period_id: int, allowance: str, amount: int, actor: str, note: str
) -> AllowanceEvent:
    """Signed manual correction; a note explaining it is mandatory."""
    if not note.strip():
        raise ValidationError("an allowance adjustment needs a note")
    return _record_event(
        store,
        period_id=period_id,
        allowance=allowance,
        kind="adjust",
        amount=amount,
        actor=actor,
        note=note,
    )


def sell_period(
    store: Store,
    *,
    member_id: int,
    plan_id: int,
    actor: str,
    starts_at: datetime | None = None,
) -> MembershipPeriod:
    """Sell one period: snapshot terms, grant allowance, charge the fee.

    Backdated starts are allowed (the desk catching up paperwork), but
    consumption only ever applies to bookings/loads priced after the sale:
    already-charged bookings are never retro-covered. One membership at a
    time — overlapping a non-cancelled period is a conflict.
    """
    actor = require_actor(actor)
    start = _second_precision(starts_at or now_utc())
    with store.transaction():
        member = get_member(store, member_id)
        if member.status == "left":
            raise ConflictError(f"member {member_id} has left the studio and cannot buy")
        plan = get_plan(store, plan_id)
        if plan.status != "active":
            raise ConflictError(f"plan {plan_id} is retired and cannot be sold")
        end = start + timedelta(days=plan.period_days)
        clash = store.one(
            "SELECT id FROM membership_periods WHERE member_id = ? AND status != 'cancelled'"
            " AND starts_at < ? AND ? < ends_at ORDER BY starts_at, id",
            (member_id, format_instant(end), format_instant(start)),
        )
        if clash is not None:
            raise ConflictError(
                "member already holds a membership period overlapping that window",
                details={"period_id": int(clash["id"])},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO membership_periods (member_id, plan_id, price_cents, period_days,"
            " included_wheel_minutes, included_firing_units, max_freeze_days, starts_at,"
            " ends_at, status, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                member_id,
                plan_id,
                plan.price_cents,
                plan.period_days,
                plan.included_wheel_minutes,
                plan.included_firing_units,
                plan.max_freeze_days,
                format_instant(start),
                format_instant(end),
                actor,
                stamp,
                stamp,
            ),
        )
        period_id = int(cursor.lastrowid or 0)
        for allowance, grant in (
            ("wheel_minutes", plan.included_wheel_minutes),
            ("firing_units", plan.included_firing_units),
        ):
            if grant > 0:
                _record_event(
                    store,
                    period_id=period_id,
                    allowance=allowance,
                    kind="grant",
                    amount=grant,
                    actor=actor,
                    note=f"plan: {plan.name}",
                )
        if plan.price_cents > 0:
            create_charge(
                store,
                member_id=member_id,
                kind="membership",
                amount_cents=plan.price_cents,
                description=f"membership plan: {plan.name}",
                actor=actor,
                source_type="membership_period",
                source_id=period_id,
            )
        store.audit(
            actor=actor,
            action="membership.sold",
            entity="membership_period",
            entity_id=period_id,
            detail={"member_id": member_id, "plan_id": plan_id, "price_cents": plan.price_cents},
        )
        return get_period(store, period_id)


def renew_period(
    store: Store,
    *,
    member_id: int,
    actor: str,
    plan_id: int | None = None,
    starts_at: datetime | None = None,
) -> MembershipPeriod:
    """Renew from the member's latest period; fresh allowance, no rollover."""
    actor = require_actor(actor)
    get_member(store, member_id)
    row = store.one(
        "SELECT * FROM membership_periods WHERE member_id = ? AND status != 'cancelled'"
        " ORDER BY ends_at DESC, id DESC",
        (member_id,),
    )
    if row is None:
        raise ConflictError(f"member {member_id} has no membership period to renew")
    previous = period_from_row(row)
    return sell_period(
        store,
        member_id=member_id,
        plan_id=plan_id if plan_id is not None else previous.plan_id,
        actor=actor,
        starts_at=starts_at if starts_at is not None else previous.window.end,
    )
