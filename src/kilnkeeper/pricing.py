"""Pure promo pricing: basket in, priced applications out.

No store access: callers load candidate rules and usage counts, and
evaluation is deterministic. Rules in the same stack group do not
stack (best discount wins); different groups stack sequentially on
the remaining eligible base; an exclusive rule suppresses all
others. Total discount never exceeds the eligible base.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.money import apply_percent, split_cents
from kilnkeeper.promos import PromoRule
from kilnkeeper.timewin import parse_instant


@dataclass(frozen=True)
class BasketLine:
    key: str
    scope: str
    amount_cents: int
    product_id: int | None = None
    plan_id: int | None = None
    resource_kind: str | None = None
    consignment: bool = False


@dataclass(frozen=True)
class PricedApplication:
    rule: PromoRule
    base_cents: int
    discount_cents: int
    line_shares: tuple[tuple[str, int], ...]


def _line_matches(rule: PromoRule, line: BasketLine) -> bool:
    if rule.scope != "any" and line.scope != rule.scope:
        return False
    if line.consignment and not rule.includes_consignment:
        return False
    if not rule.targets:
        return True
    for target in rule.targets:
        if target.target_type == "product" and line.product_id == target.target_id:
            return True
        if target.target_type == "plan" and line.plan_id == target.target_id:
            return True
        if target.target_type == "resource_kind" and line.resource_kind == target.target_key:
            return True
    return False


def eligible_lines(rule: PromoRule, lines: list[BasketLine]) -> list[BasketLine]:
    return [line for line in lines if _line_matches(rule, line)]


def rule_discount(
    rule: PromoRule, base_cents: int, *, min_check_base_cents: int | None = None
) -> int:
    # The minimum subtotal is judged on the original eligible base,
    # not on what earlier stacked discounts left behind.
    judged = base_cents if min_check_base_cents is None else min_check_base_cents
    if judged < rule.min_subtotal_cents or base_cents <= 0:
        return 0
    if rule.kind == "percent":
        assert rule.percent is not None
        discount = apply_percent(base_cents, rule.percent)
    else:
        assert rule.amount_cents is not None
        discount = rule.amount_cents
    if rule.cap_cents is not None:
        discount = min(discount, rule.cap_cents)
    return min(discount, base_cents)


def rule_is_live(rule: PromoRule, *, now: datetime) -> bool:
    if rule.status != "active":
        return False
    if rule.starts_at is not None and parse_instant(rule.starts_at) > now:
        return False
    return not (rule.ends_at is not None and parse_instant(rule.ends_at) <= now)


def evaluate_promos(
    rules: list[PromoRule],
    lines: list[BasketLine],
    *,
    now: datetime,
    manual_discount_cents: int = 0,
) -> list[PricedApplication]:
    """Price live rules against a basket, honouring stacking."""
    candidates: list[tuple[PromoRule, list[BasketLine], int]] = []
    for rule in sorted(rules, key=lambda item: (item.priority, item.id)):
        if not rule_is_live(rule, now=now):
            continue
        if manual_discount_cents > 0 and not rule.combinable_with_manual:
            continue
        matched = eligible_lines(rule, lines)
        base = sum(line.amount_cents for line in matched)
        discount = rule_discount(rule, base)
        if discount > 0:
            candidates.append((rule, matched, discount))
    if not candidates:
        return []
    exclusive = [item for item in candidates if item[0].exclusive]
    if exclusive:
        candidates = [max(exclusive, key=lambda item: item[2])]
    else:
        best_by_group: dict[str, tuple[PromoRule, list[BasketLine], int]] = {}
        for item in candidates:
            group = item[0].stack_group
            if group not in best_by_group or item[2] > best_by_group[group][2]:
                best_by_group[group] = item
        candidates = sorted(best_by_group.values(), key=lambda item: (item[0].priority, item[0].id))
    remaining = {line.key: line.amount_cents for line in lines}
    applications: list[PricedApplication] = []
    for rule, matched, _initial in candidates:
        base = sum(remaining[line.key] for line in matched)
        original_base = sum(line.amount_cents for line in matched)
        discount = rule_discount(rule, base, min_check_base_cents=original_base)
        if discount <= 0:
            continue
        shares = split_cents(discount, [remaining[line.key] for line in matched])
        line_shares = tuple((line.key, share) for line, share in zip(matched, shares, strict=True))
        for key, share in line_shares:
            remaining[key] -= share
        applications.append(PricedApplication(rule, base, discount, line_shares))
    return applications


def require_coded_applied(
    coded: list[PromoRule],
    applications: list[PricedApplication],
    lines: list[BasketLine],
    *,
    now: datetime,
    manual_discount_cents: int = 0,
) -> None:
    """A code the customer handed over must apply or explain itself.

    Automatic rules may silently not match; a coded rule that is
    expired, paused, out of scope, below its minimum, suppressed by
    stacking, or blocked by a manual discount raises instead of
    quietly charging full price.
    """
    from kilnkeeper.errors import ValidationError

    applied = {item.rule.id for item in applications}
    for rule in coded:
        if rule.id in applied:
            continue
        if rule.status != "active":
            reason = f"promo code {rule.code} is {rule.status}"
        elif not rule_is_live(rule, now=now):
            reason = f"promo code {rule.code} is not currently valid"
        elif manual_discount_cents > 0 and not rule.combinable_with_manual:
            reason = f"promo code {rule.code} cannot combine with a manual discount"
        elif not eligible_lines(rule, lines):
            reason = f"promo code {rule.code} does not apply to this purchase"
        elif sum(line.amount_cents for line in eligible_lines(rule, lines)) < (
            rule.min_subtotal_cents
        ):
            reason = f"promo code {rule.code} needs a larger subtotal"
        else:
            reason = f"promo code {rule.code} was superseded by a better promotion"
        raise ValidationError(reason, details={"promo_rule_id": rule.id, "code": rule.code})
