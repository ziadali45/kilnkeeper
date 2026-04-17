"""Promotion rules: price reductions, coded or automatic.

A rule is percent xor fixed, optionally capped, with a validity
window, usage limits, a scope and optional targets. Rules in the
same stack group do not stack; an exclusive rule suppresses all
others. Applications snapshot the rule, so retiring or editing a
rule never rewrites history.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = ("active", "paused", "retired")
SCOPES = ("shop", "booking", "membership", "commission", "any")
TARGET_TYPES = ("product", "plan", "resource_kind")
BEARERS = ("studio", "maker")


@dataclass(frozen=True)
class PromoTarget:
    target_type: str
    target_id: int | None
    target_key: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "target_type": self.target_type,
            "target_id": self.target_id,
            "target_key": self.target_key,
        }


@dataclass(frozen=True)
class PromoRule:
    id: int
    name: str
    code: str | None
    status: str
    kind: str
    percent: int | None
    amount_cents: int | None
    cap_cents: int | None
    min_subtotal_cents: int
    scope: str
    starts_at: str | None
    ends_at: str | None
    usage_limit: int | None
    per_member_limit: int | None
    stack_group: str
    exclusive: bool
    combinable_with_manual: bool
    discount_bearer: str
    includes_consignment: bool
    requires_membership: bool
    first_purchase_only: bool
    priority: int
    targets: tuple[PromoTarget, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "code": self.code,
            "status": self.status,
            "kind": self.kind,
            "percent": self.percent,
            "amount_cents": self.amount_cents,
            "cap_cents": self.cap_cents,
            "min_subtotal_cents": self.min_subtotal_cents,
            "scope": self.scope,
            "starts_at": self.starts_at,
            "ends_at": self.ends_at,
            "usage_limit": self.usage_limit,
            "per_member_limit": self.per_member_limit,
            "stack_group": self.stack_group,
            "exclusive": self.exclusive,
            "combinable_with_manual": self.combinable_with_manual,
            "discount_bearer": self.discount_bearer,
            "includes_consignment": self.includes_consignment,
            "requires_membership": self.requires_membership,
            "first_purchase_only": self.first_purchase_only,
            "priority": self.priority,
            "targets": [target.to_dict() for target in self.targets],
        }


def normalise_promo_code(code: str | None) -> str | None:
    if code is None:
        return None
    cleaned = "".join(code.split()).upper()
    if not cleaned:
        raise ValidationError("promo code must not be blank")
    return cleaned


def dedupe_promo_codes(codes: list[str] | None) -> list[str]:
    """Normalised codes, duplicates refused with a clear message."""
    seen: set[str] = set()
    result: list[str] = []
    for code in codes or []:
        cleaned = normalise_promo_code(code)
        assert cleaned is not None
        if cleaned in seen:
            raise ValidationError(f"promo code {cleaned} was given twice")
        seen.add(cleaned)
        result.append(cleaned)
    return result


def _from_row(
    store: Store, row: sqlite3.Row, targets: tuple[PromoTarget, ...] | None = None
) -> PromoRule:
    if targets is None:
        targets = tuple(
            PromoTarget(str(item["target_type"]), item["target_id"], item["target_key"])
            for item in store.all(
                "SELECT * FROM promo_rule_targets WHERE rule_id = ? ORDER BY id",
                (int(row["id"]),),
            )
        )
    return PromoRule(
        id=int(row["id"]),
        name=str(row["name"]),
        code=row["code"],
        status=str(row["status"]),
        kind=str(row["kind"]),
        percent=row["percent"],
        amount_cents=row["amount_cents"],
        cap_cents=row["cap_cents"],
        min_subtotal_cents=int(row["min_subtotal_cents"]),
        scope=str(row["scope"]),
        starts_at=row["starts_at"],
        ends_at=row["ends_at"],
        usage_limit=row["usage_limit"],
        per_member_limit=row["per_member_limit"],
        stack_group=str(row["stack_group"]),
        exclusive=bool(row["exclusive"]),
        combinable_with_manual=bool(row["combinable_with_manual"]),
        discount_bearer=str(row["discount_bearer"]),
        includes_consignment=bool(row["includes_consignment"]),
        requires_membership=bool(row["requires_membership"]),
        first_purchase_only=bool(row["first_purchase_only"]),
        priority=int(row["priority"]),
        targets=targets,
    )


def get_rule(store: Store, rule_id: int) -> PromoRule:
    row = store.one("SELECT * FROM promo_rules WHERE id = ?", (rule_id,))
    if row is None:
        raise ValidationError(f"no promo rule with id {rule_id}")
    return _from_row(store, row)


def find_rule_by_code(store: Store, code: str) -> PromoRule | None:
    row = store.one(
        "SELECT * FROM promo_rules WHERE code = ? COLLATE NOCASE",
        (normalise_promo_code(code),),
    )
    return None if row is None else _from_row(store, row)


def list_rules(
    store: Store,
    *,
    status: str | None = None,
    scope: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[PromoRule]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    builder.choice("scope", scope, SCOPES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM promo_rules{builder.where()} ORDER BY priority, id{page}",
        [*builder.params, *page_params],
    )
    return _from_rows(store, rows)


def _from_rows(store: Store, rows: list[sqlite3.Row]) -> list[PromoRule]:
    if not rows:
        return []
    ids = [int(row["id"]) for row in rows]
    placeholders = ", ".join("?" for _ in ids)
    grouped: dict[int, list[PromoTarget]] = {rule_id: [] for rule_id in ids}
    for item in store.all(
        f"SELECT * FROM promo_rule_targets WHERE rule_id IN ({placeholders}) ORDER BY id",
        ids,
    ):
        grouped[int(item["rule_id"])].append(
            PromoTarget(str(item["target_type"]), item["target_id"], item["target_key"])
        )
    return [_from_row(store, row, tuple(grouped[int(row["id"])])) for row in rows]


def automatic_rules(store: Store, *, scope: str | None = None) -> list[PromoRule]:
    """All live automatic (code-less) rules for a scope, uncapped."""
    if scope is not None and scope not in SCOPES:
        raise ValidationError(f"scope must be one of {SCOPES}, got {scope!r}")
    rows = store.all(
        "SELECT * FROM promo_rules WHERE status = 'active' AND code IS NULL"
        " AND (? IS NULL OR scope IN (?, 'any')) ORDER BY priority, id",
        (scope, scope),
    )
    return _from_rows(store, rows)


def create_rule(
    store: Store,
    *,
    name: str,
    actor: str,
    code: str | None = None,
    percent: int | None = None,
    amount_cents: int | None = None,
    cap_cents: int | None = None,
    min_subtotal_cents: int = 0,
    scope: str = "any",
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    usage_limit: int | None = None,
    per_member_limit: int | None = None,
    stack_group: str = "default",
    exclusive: bool = False,
    combinable_with_manual: bool = True,
    discount_bearer: str = "studio",
    includes_consignment: bool = False,
    requires_membership: bool = False,
    first_purchase_only: bool = False,
    priority: int = 100,
    targets: list[PromoTarget] | None = None,
    now: datetime | None = None,
) -> PromoRule:
    actor = require_actor(actor)
    if not name.strip():
        raise ValidationError("a promo rule needs a name")
    if (percent is None) == (amount_cents is None):
        raise ValidationError("a promo rule is percent xor fixed; pass exactly one")
    if percent is not None and not 1 <= percent <= 100:
        raise ValidationError("percent must be between 1 and 100")
    if amount_cents is not None and amount_cents <= 0:
        raise ValidationError("fixed amount must be positive")
    if cap_cents is not None and cap_cents <= 0:
        raise ValidationError("cap must be positive")
    if min_subtotal_cents < 0:
        raise ValidationError("min_subtotal_cents must not be negative")
    if scope not in SCOPES:
        raise ValidationError(f"scope must be one of {SCOPES}, got {scope!r}")
    if discount_bearer not in BEARERS:
        raise ValidationError(f"discount_bearer must be one of {BEARERS}")
    if starts_at is not None and ends_at is not None and starts_at >= ends_at:
        raise ValidationError("promo validity window must start before it ends")
    for label, limit in (("usage_limit", usage_limit), ("per_member_limit", per_member_limit)):
        if limit is not None and limit <= 0:
            raise ValidationError(f"{label} must be positive")
    cleaned_code = normalise_promo_code(code)
    kind = "percent" if percent is not None else "fixed"
    stamp = format_instant(now or now_utc())
    with store.transaction():
        if cleaned_code is not None and find_rule_by_code(store, cleaned_code) is not None:
            raise ConflictError(f"promo code {cleaned_code} already exists")
        cursor = store.execute(
            "INSERT INTO promo_rules (name, code, kind, percent, amount_cents,"
            " cap_cents, min_subtotal_cents, scope, starts_at, ends_at,"
            " usage_limit, per_member_limit, stack_group, exclusive,"
            " combinable_with_manual, discount_bearer, includes_consignment,"
            " requires_membership, first_purchase_only, priority, created_by,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                name.strip(),
                cleaned_code,
                kind,
                percent,
                amount_cents,
                cap_cents,
                min_subtotal_cents,
                scope,
                format_instant(starts_at) if starts_at else None,
                format_instant(ends_at) if ends_at else None,
                usage_limit,
                per_member_limit,
                stack_group.strip() or "default",
                int(exclusive),
                int(combinable_with_manual),
                discount_bearer,
                int(includes_consignment),
                int(requires_membership),
                int(first_purchase_only),
                priority,
                actor,
                stamp,
                stamp,
            ),
        )
        rule_id = int(cursor.lastrowid or 0)
        seen_targets: set[tuple[str, int | None, str | None]] = set()
        for target in targets or []:
            if target.target_type not in TARGET_TYPES:
                raise ValidationError(f"target_type must be one of {TARGET_TYPES}")
            if (target.target_id is None) == (target.target_key is None):
                raise ValidationError("a target needs exactly one of id or key")
            identity = (target.target_type, target.target_id, target.target_key)
            if identity in seen_targets:
                raise ValidationError(f"duplicate promo target {identity}")
            seen_targets.add(identity)
            if target.target_type == "product":
                if (
                    target.target_id is None
                    or store.one("SELECT id FROM shop_products WHERE id = ?", (target.target_id,))
                    is None
                ):
                    raise ValidationError(f"no shop product with id {target.target_id}")
            elif target.target_type == "plan":
                if (
                    target.target_id is None
                    or store.one(
                        "SELECT id FROM membership_plans WHERE id = ?", (target.target_id,)
                    )
                    is None
                ):
                    raise ValidationError(f"no membership plan with id {target.target_id}")
            elif target.target_key not in ("wheel", "kiln", "shelf", "table", "room"):
                raise ValidationError(
                    f"resource_kind target must be a resource kind, got {target.target_key!r}"
                )
            store.execute(
                "INSERT INTO promo_rule_targets (rule_id, target_type, target_id,"
                " target_key) VALUES (?, ?, ?, ?)",
                (rule_id, target.target_type, target.target_id, target.target_key),
            )
        store.audit(
            actor=actor,
            action="promo.created",
            entity="promo_rule",
            entity_id=rule_id,
            detail={"name": name.strip(), "code": cleaned_code, "scope": scope},
        )
        return get_rule(store, rule_id)


def set_rule_status(store: Store, rule_id: int, status: str, *, actor: str) -> PromoRule:
    actor = require_actor(actor)
    if status not in STATUSES:
        raise ValidationError(f"status must be one of {STATUSES}, got {status!r}")
    with store.transaction():
        rule = get_rule(store, rule_id)
        if rule.status == "retired" and status != "retired":
            raise ConflictError("a retired promo rule cannot be reactivated")
        store.execute(
            "UPDATE promo_rules SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), rule_id),
        )
        store.audit(
            actor=actor,
            action=f"promo.{status}",
            entity="promo_rule",
            entity_id=rule_id,
            detail={"from": rule.status},
        )
        return get_rule(store, rule_id)
