"""Membership period and freeze records with their read queries.

Split from :mod:`kilnkeeper.memberships` (selling, renewal and
coverage) so the records can be imported without the pricing stack.
``memberships`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.allowance import ALLOWANCES
from kilnkeeper.errors import ValidationError
from kilnkeeper.query import get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, parse_instant

PERIOD_STATUSES = ("active", "cancelled")


def second_precision(instant: datetime) -> datetime:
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
    grace_days: int
    window: Window
    status: str
    cancelled_at: str | None
    cancel_reason: str | None
    created_by: str
    list_price_cents: int = 0
    promo_discount_cents: int = 0

    @property
    def grace_end(self) -> datetime:
        """Coverage continues until here, ``grace_days`` past the term."""
        return self.window.end + timedelta(days=self.grace_days)

    def in_grace_at(self, instant: datetime) -> bool:
        return self.window.end <= instant < self.grace_end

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
            "grace_days": self.grace_days,
            "window": self.window.to_dict(),
            "status": self.status,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
            "created_by": self.created_by,
            "list_price_cents": self.list_price_cents,
            "promo_discount_cents": self.promo_discount_cents,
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

    def covers(self, instant: datetime) -> bool:
        return self.window.start <= instant < self.effective_end

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "period_id": self.period_id,
            "window": self.window.to_dict(),
            "reason": self.reason,
            "created_by": self.created_by,
            "lifted_at": self.lifted_at,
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
        grace_days=int(row["grace_days"]),
        window=Window(parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"]))),
        status=str(row["status"]),
        cancelled_at=row["cancelled_at"],
        cancel_reason=row["cancel_reason"],
        created_by=str(row["created_by"]),
        list_price_cents=int(row["list_price_cents"] or row["price_cents"]),
        promo_discount_cents=int(row["promo_discount_cents"]),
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
    return period_from_row(get_or_404(store, "membership period", period_id))


def list_freezes(
    store: Store, period_id: int, *, limit: int | None = None, offset: int = 0
) -> list[MembershipFreeze]:
    get_period(store, period_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM membership_freezes WHERE period_id = ? ORDER BY starts_at, id{page}",
        (period_id, *page_params),
    )
    return [freeze_from_row(row) for row in rows]


def frozen_at(store: Store, period_id: int, instant: datetime) -> bool:
    moment = second_precision(instant)
    return any(freeze.covers(moment) for freeze in list_freezes(store, period_id))
