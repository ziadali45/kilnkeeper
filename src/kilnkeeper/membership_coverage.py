"""Membership coverage queries: which period covers an instant.

Split from :mod:`kilnkeeper.memberships` (selling and renewing);
``memberships`` re-exports these names. Coverage is judged at the
booking or load start, and a period frozen at that instant does
not cover.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.allowance import ALLOWANCES, allowance_balance
from kilnkeeper.errors import ValidationError
from kilnkeeper.members import get_member
from kilnkeeper.membership_model import (
    PERIOD_STATUSES,
    MembershipPeriod,
    frozen_at,
    period_from_row,
    second_precision,
)
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def period_at(store: Store, member_id: int, instant: datetime) -> MembershipPeriod | None:
    """The non-cancelled period containing ``instant``, frozen or not."""
    moment = format_instant(second_precision(instant))
    row = store.one(
        "SELECT * FROM membership_periods WHERE member_id = ? AND status = 'active'"
        " AND starts_at <= ? AND ? < ends_at ORDER BY starts_at, id",
        (member_id, moment, moment),
    )
    return None if row is None else period_from_row(row)


def grace_period_at(store: Store, member_id: int, instant: datetime) -> MembershipPeriod | None:
    """The period whose post-term grace window contains ``instant``."""
    moment = format_instant(second_precision(instant))
    row = store.one(
        "SELECT * FROM membership_periods WHERE member_id = ? AND status = 'active'"
        " AND grace_days > 0 AND datetime(ends_at) <= datetime(?)"
        " AND datetime(?) < datetime(ends_at, '+' || grace_days || ' days')"
        " ORDER BY ends_at DESC, id DESC",
        (member_id, moment, moment),
    )
    return None if row is None else period_from_row(row)


def applicable_period(store: Store, member_id: int, instant: datetime) -> MembershipPeriod | None:
    """The period that covers pricing at ``instant``: containing, not frozen.

    A period inside its grace window still covers (allowance remains
    usable); a newer containing period always wins over an older grace.
    """
    period = period_at(store, member_id, instant)
    if period is None:
        return grace_period_at(store, member_id, instant)
    if frozen_at(store, period.id, instant):
        return None
    return period


def coverage(
    store: Store, *, member_id: int, instant: datetime, allowance: str, wanted: int
) -> tuple[MembershipPeriod | None, int]:
    """How much of ``wanted`` the member's allowance covers at ``instant``."""
    if wanted <= 0:
        return None, 0
    period = applicable_period(store, member_id, instant)
    if period is None:
        return None, 0
    remaining = allowance_balance(store, period.id, allowance)
    return period, max(0, min(remaining, wanted))


def list_periods(
    store: Store,
    *,
    member_id: int | None = None,
    status: str | None = None,
    expiring_within_days: int | None = None,
    at: datetime | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[MembershipPeriod]:
    if member_id is not None:
        get_member(store, member_id)
    builder = ClauseBuilder().eq("member_id", member_id)
    builder.choice("status", status, PERIOD_STATUSES)
    if expiring_within_days is not None:
        if expiring_within_days < 0:
            raise ValidationError("expiring_within_days must not be negative")
        moment = second_precision(at or now_utc())
        builder.raw(
            "status = 'active' AND ends_at > ? AND ends_at <= ?",
            format_instant(moment),
            format_instant(moment + timedelta(days=expiring_within_days)),
        )
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM membership_periods{builder.where()} ORDER BY ends_at, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [period_from_row(row) for row in rows]


def membership_status(
    store: Store, member_id: int, *, at: datetime | None = None
) -> dict[str, object]:
    """Period, freeze state and remaining allowance for a member at ``at``."""
    get_member(store, member_id)
    moment = second_precision(at or now_utc())
    period = period_at(store, member_id, moment)
    in_grace = False
    if period is None:
        period = grace_period_at(store, member_id, moment)
        in_grace = period is not None
    if period is None:
        return {
            "member_id": member_id,
            "at": format_instant(moment),
            "period": None,
            "frozen": False,
            "in_grace": False,
            "remaining": {allowance: 0 for allowance in ALLOWANCES},
            "days_left": 0,
        }
    coverage_end = period.grace_end if in_grace else period.window.end
    remaining_seconds = int((coverage_end - moment).total_seconds())
    return {
        "member_id": member_id,
        "at": format_instant(moment),
        "period": period.to_dict(),
        "frozen": frozen_at(store, period.id, moment),
        "in_grace": in_grace,
        "remaining": {
            allowance: allowance_balance(store, period.id, allowance) for allowance in ALLOWANCES
        },
        "days_left": remaining_seconds // 86400,
    }
