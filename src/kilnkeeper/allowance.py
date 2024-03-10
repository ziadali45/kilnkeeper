"""The membership allowance ledger: grants, consumption and releases.

Included wheel minutes and firing units are append-only events, exactly
like money in :mod:`kilnkeeper.billing`: the remaining allowance is
always derived from the events that explain it, and every consumption
points at the booking or load item that caused it. Consumption and
release are idempotent per source — a retried cancel cannot release the
same minutes twice, and a source re-recorded with different terms is a
conflict, never a silent rewrite.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from kilnkeeper.errors import ConflictError, InsufficientAllowanceError, ValidationError
from kilnkeeper.query import get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant

ALLOWANCES = ("wheel_minutes", "firing_units")
EVENT_KINDS = ("grant", "consume", "release", "adjust")
# Sign each kind must carry; adjust is the only signed-either-way kind.
_KIND_SIGNS = {"grant": 1, "consume": -1, "release": 1}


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


def _require_allowance(allowance: str) -> None:
    if allowance not in ALLOWANCES:
        raise ValidationError(f"allowance must be one of {ALLOWANCES}, got {allowance!r}")


def record_allowance_event(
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
    _require_allowance(allowance)
    if kind not in EVENT_KINDS:
        raise ValidationError(f"allowance event kind must be one of {EVENT_KINDS}, got {kind!r}")
    if amount == 0:
        raise ValidationError("an allowance event of zero explains nothing; skip it")
    sign = _KIND_SIGNS.get(kind)
    if sign is not None and (amount > 0) != (sign > 0):
        raise ValidationError(
            f"a {kind} allowance event must be {'positive' if sign > 0 else 'negative'}"
        )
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


def allowance_balance(store: Store, period_id: int, allowance: str) -> int:
    """Remaining allowance, derived from the event ledger."""
    _require_allowance(allowance)
    get_or_404(store, "membership period", period_id)
    total = store.scalar(
        "SELECT COALESCE(SUM(amount), 0) FROM allowance_events"
        " WHERE period_id = ? AND allowance = ?",
        (period_id, allowance),
    )
    return total if isinstance(total, int) else 0


def allowance_events(
    store: Store, period_id: int, *, limit: int | None = None, offset: int = 0
) -> list[AllowanceEvent]:
    get_or_404(store, "membership period", period_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM allowance_events WHERE period_id = ? ORDER BY id{page}",
        (period_id, *page_params),
    )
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
    """Record consumption of ``amount`` units; idempotent per source.

    The balance guard lives here, not only in callers' coverage checks:
    a fresh consumption may never drive the ledger below zero. A replay
    of an already-recorded source skips the guard (it already happened).
    """
    if amount <= 0:
        raise ValidationError("consumption amount must be greater than zero")
    existing = store.one(
        "SELECT id FROM allowance_events WHERE source_type = ? AND source_id = ?"
        " AND allowance = ? AND kind = 'consume'",
        (source_type, source_id, allowance),
    )
    if existing is None:
        balance = allowance_balance(store, period_id, allowance)
        if amount > balance:
            raise InsufficientAllowanceError(
                f"period {period_id} has {balance} {allowance} left, {amount} requested",
                details={"period_id": period_id, "allowance": allowance, "available": balance},
            )
    return record_allowance_event(
        store,
        period_id=period_id,
        allowance=allowance,
        kind="consume",
        amount=-amount,
        actor=actor,
        source_type=source_type,
        source_id=source_id,
    )


def _release_target_period_id(store: Store, period_id: int) -> int:
    period = get_or_404(store, "membership period", period_id)
    now = now_utc()
    moment = format_instant(now)
    grace_end = parse_instant(str(period["ends_at"])) + timedelta(days=int(period["grace_days"]))
    if str(period["status"]) == "active" and grace_end > now:
        return period_id
    current = store.one(
        "SELECT id FROM membership_periods WHERE member_id = ? AND status = 'active'"
        " AND starts_at <= ?"
        " AND datetime(?) < datetime(ends_at, '+' || grace_days || ' days')"
        " ORDER BY starts_at DESC, id DESC",
        (int(period["member_id"]), moment, moment),
    )
    return period_id if current is None else int(current["id"])


def release_allowance(
    store: Store,
    *,
    allowance: str,
    source_type: str,
    source_id: int,
    actor: str,
) -> AllowanceEvent | None:
    """Hand back a source's consumption; ``None`` when nothing was consumed.

    The credit lands in the consuming period while that period is still
    live. If it has since been cancelled or has ended (plan change,
    expiry) and the member now holds a current period, the release is
    redirected there instead of stranding usable-looking balance in a
    dead period; with no current period it stays in the original ledger.
    """
    _require_allowance(allowance)
    consume = store.one(
        "SELECT * FROM allowance_events WHERE source_type = ? AND source_id = ?"
        " AND allowance = ? AND kind = 'consume'",
        (source_type, source_id, allowance),
    )
    if consume is None:
        return None
    return record_allowance_event(
        store,
        period_id=_release_target_period_id(store, int(consume["period_id"])),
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
    """Signed manual correction; a note explaining it is mandatory.

    Bounded so a correction cannot mint allowance: one adjustment may not
    exceed the period's sold grant for that allowance, may not drive the
    balance below zero, and is refused on a cancelled period.
    """
    if not note.strip():
        raise ValidationError("an allowance adjustment needs a note")
    _require_allowance(allowance)
    period = get_or_404(store, "membership period", period_id)
    if str(period["status"]) == "cancelled":
        raise ConflictError(f"period {period_id} is cancelled; its allowance is closed")
    grant_column = (
        "included_wheel_minutes" if allowance == "wheel_minutes" else "included_firing_units"
    )
    grant = int(period[grant_column])
    if amount > grant:
        raise ValidationError(
            f"an allowance adjustment may not exceed the sold grant of {grant} {allowance}"
        )
    if allowance_balance(store, period_id, allowance) + amount < 0:
        raise ValidationError("an allowance adjustment may not drive the balance below zero")
    return record_allowance_event(
        store,
        period_id=period_id,
        allowance=allowance,
        kind="adjust",
        amount=amount,
        actor=actor,
        note=note,
    )
