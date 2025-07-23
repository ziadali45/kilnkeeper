"""Recording promo applications and enforcing usage limits.

Checks run inside the caller's transaction: total and per-member
usage counted from ``applied`` applications, first-purchase and
membership eligibility derived, walk-ins refused for per-member
rules. Releasing frees usage; a retry finds the existing row.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.memberships import applicable_period
from kilnkeeper.pricing import PricedApplication
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class PromoApplication:
    id: int
    promo_rule_id: int
    code: str | None
    name: str
    source_type: str
    source_id: int
    member_id: int | None
    base_cents: int
    discount_cents: int
    status: str
    applied_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "promo_rule_id": self.promo_rule_id,
            "code": self.code,
            "name": self.name,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "member_id": self.member_id,
            "base_cents": self.base_cents,
            "discount_cents": self.discount_cents,
            "status": self.status,
            "applied_at": self.applied_at,
        }


def _from_row(row: sqlite3.Row) -> PromoApplication:
    return PromoApplication(
        id=int(row["id"]),
        promo_rule_id=int(row["promo_rule_id"]),
        code=row["code"],
        name=str(row["name"]),
        source_type=str(row["source_type"]),
        source_id=int(row["source_id"]),
        member_id=row["member_id"],
        base_cents=int(row["base_cents"]),
        discount_cents=int(row["discount_cents"]),
        status=str(row["status"]),
        applied_at=str(row["applied_at"]),
    )


def _count(store: Store, sql: str, params: tuple[object, ...]) -> int:
    row = store.one(sql, params)
    return int(row["n"]) if row is not None else 0


def _prior_purchases(store: Store, member_id: int, *, source_type: str, source_id: int) -> int:
    """Purchases before this one: charges and member shop sales.

    The current purchase is excluded by source identity so the
    charge or sale being priced does not disqualify itself.
    """
    charges = _count(
        store,
        "SELECT COUNT(*) AS n FROM charges WHERE member_id = ?"
        " AND voided_at IS NULL AND amount_cents > 0"
        " AND NOT (COALESCE(source_type, '') = ? AND COALESCE(source_id, 0) = ?)",
        (member_id, source_type, source_id),
    )
    sales = _count(
        store,
        "SELECT COUNT(*) AS n FROM shop_sales WHERE member_id = ?"
        " AND status != 'voided' AND NOT (? = 'shop_sale' AND id = ?)",
        (member_id, source_type, source_id),
    )
    promos = _count(
        store,
        "SELECT COUNT(*) AS n FROM promo_applications"
        " WHERE member_id = ? AND status = 'applied'"
        " AND NOT (source_type = ? AND source_id = ?)",
        (member_id, source_type, source_id),
    )
    return charges + sales + promos


def check_usage(
    store: Store,
    priced: PricedApplication,
    *,
    member_id: int | None,
    now: datetime,
    source_type: str = "",
    source_id: int = 0,
) -> None:
    rule = priced.rule
    if rule.usage_limit is not None:
        used = _count(
            store,
            "SELECT COUNT(*) AS n FROM promo_applications"
            " WHERE promo_rule_id = ? AND status = 'applied'",
            (rule.id,),
        )
        if used >= rule.usage_limit:
            raise ConflictError(
                f"promo {rule.name} has reached its usage limit",
                details={"promo_rule_id": rule.id, "usage_limit": rule.usage_limit},
            )
    if (rule.per_member_limit is not None or rule.first_purchase_only) and member_id is None:
        raise ConflictError(
            f"promo {rule.name} needs a member; walk-ins cannot use it",
            details={"promo_rule_id": rule.id},
        )
    if rule.per_member_limit is not None:
        used = _count(
            store,
            "SELECT COUNT(*) AS n FROM promo_applications"
            " WHERE promo_rule_id = ? AND member_id = ? AND status = 'applied'",
            (rule.id, member_id),
        )
        if used >= rule.per_member_limit:
            raise ConflictError(
                f"member has reached the per-member limit for {rule.name}",
                details={"promo_rule_id": rule.id, "per_member_limit": rule.per_member_limit},
            )
    if rule.first_purchase_only:
        assert member_id is not None
        prior = _prior_purchases(store, member_id, source_type=source_type, source_id=source_id)
        if prior > 0:
            raise ConflictError(
                f"promo {rule.name} is for a first purchase only",
                details={"promo_rule_id": rule.id, "member_id": member_id},
            )
    if rule.requires_membership and (
        member_id is None or applicable_period(store, member_id, now) is None
    ):
        raise ConflictError(
            f"promo {rule.name} requires an active membership",
            details={"promo_rule_id": rule.id, "member_id": member_id},
        )


def record_applications(
    store: Store,
    priced: list[PricedApplication],
    *,
    source_type: str,
    source_id: int,
    member_id: int | None,
    actor: str,
    now: datetime | None = None,
) -> list[PromoApplication]:
    actor = require_actor(actor)
    moment = now or now_utc()
    recorded: list[PromoApplication] = []
    with store.transaction():
        for item in priced:
            prior = store.one(
                "SELECT * FROM promo_applications WHERE source_type = ?"
                " AND source_id = ? AND promo_rule_id = ?",
                (source_type, source_id, item.rule.id),
            )
            if prior is not None:
                existing = _from_row(prior)
                if existing.discount_cents != item.discount_cents:
                    raise ConflictError(
                        "promo already applied with a different discount",
                        details={"application_id": existing.id},
                    )
                recorded.append(existing)
                continue
            check_usage(
                store,
                item,
                member_id=member_id,
                now=moment,
                source_type=source_type,
                source_id=source_id,
            )
            cursor = store.execute(
                "INSERT INTO promo_applications (promo_rule_id, code, name, kind,"
                " percent, amount_cents, cap_cents, discount_bearer, source_type,"
                " source_id, member_id, base_cents, discount_cents, applied_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item.rule.id,
                    item.rule.code,
                    item.rule.name,
                    item.rule.kind,
                    item.rule.percent,
                    item.rule.amount_cents,
                    item.rule.cap_cents,
                    item.rule.discount_bearer,
                    source_type,
                    source_id,
                    member_id,
                    item.base_cents,
                    item.discount_cents,
                    format_instant(moment),
                ),
            )
            application_id = int(cursor.lastrowid or 0)
            store.audit(
                actor=actor,
                action="promo.applied",
                entity="promo_rule",
                entity_id=item.rule.id,
                detail={
                    "source_type": source_type,
                    "source_id": source_id,
                    "discount_cents": item.discount_cents,
                },
            )
            row = store.one("SELECT * FROM promo_applications WHERE id = ?", (application_id,))
            assert row is not None
            recorded.append(_from_row(row))
    return recorded


def release_applications(
    store: Store, *, source_type: str, source_id: int, actor: str, reason: str
) -> int:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("releasing promo applications needs a reason")
    with store.transaction():
        cursor = store.execute(
            "UPDATE promo_applications SET status = 'released', released_at = ?,"
            " release_reason = ? WHERE source_type = ? AND source_id = ?"
            " AND status = 'applied'",
            (format_instant(now_utc()), reason.strip(), source_type, source_id),
        )
        released = int(cursor.rowcount or 0)
        if released:
            store.audit(
                actor=actor,
                action="promo.released",
                entity="promo_application",
                entity_id=source_id,
                detail={"source_type": source_type, "released": released},
            )
        return released


def list_applications(
    store: Store,
    *,
    source_type: str,
    source_id: int,
    limit: int | None = None,
    offset: int = 0,
) -> list[PromoApplication]:
    from kilnkeeper.query import page_clause

    page, page_params = page_clause(limit, offset)
    rows = store.all(
        "SELECT * FROM promo_applications WHERE source_type = ? AND source_id = ?"
        f" ORDER BY id{page}",
        (source_type, source_id, *page_params),
    )
    return [_from_row(row) for row in rows]
