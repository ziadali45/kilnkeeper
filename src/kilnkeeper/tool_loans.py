"""Tool library: catalogue, checkout, return, lost and found.

Deposit accounting is gross, never netted: the deposit is charged at
checkout, overdue and damage are charged gross at return, and the
deposit is refunded gross as an adjustment. The statement shows every
leg and the balance nets correctly with no netting arithmetic.
"""

from __future__ import annotations

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc
from kilnkeeper.tool_model import CATEGORIES, CONDITIONS, Tool, find_tool_by_code, get_tool

MAX_CENTS = 100_000_000


def _cents(value: int, field: str, *, positive: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer number of cents")
    low = 1 if positive else 0
    if not low <= value <= MAX_CENTS:
        raise ValidationError(f"{field} must be between {low} and {MAX_CENTS} cents")
    return value


def _code(raw: str) -> str:
    code = raw.strip().upper()
    if not code or len(code) > 32 or any(c.isspace() for c in code):
        raise ValidationError("tool code must be 1-32 characters without spaces")
    return code


def add_tool(
    store: Store,
    *,
    code: str,
    name: str,
    category: str,
    replacement_value_cents: int,
    actor: str,
    deposit_cents: int = 0,
    daily_overdue_fee_cents: int = 0,
    condition: str = "good",
    notes: str = "",
) -> Tool:
    actor = require_actor(actor)
    cleaned = _code(code)
    label = " ".join(name.split())
    if not label or len(label) > 120:
        raise ValidationError("tool name must be 1-120 characters")
    if category not in CATEGORIES:
        raise ValidationError(f"category must be one of {CATEGORIES}, got {category!r}")
    if condition not in CONDITIONS:
        raise ValidationError(f"condition must be one of {CONDITIONS}, got {condition!r}")
    value = _cents(replacement_value_cents, "replacement_value_cents", positive=True)
    deposit = _cents(deposit_cents, "deposit_cents")
    daily = _cents(daily_overdue_fee_cents, "daily_overdue_fee_cents")
    if deposit > value:
        raise ValidationError("deposit must not exceed replacement value")
    status = "out_of_service" if condition in ("damaged", "broken") else "available"
    with store.transaction():
        existing = find_tool_by_code(store, cleaned)
        if existing is not None:
            raise ConflictError(f"tool {cleaned} already exists", details={"tool_id": existing.id})
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO tools (code, name, category, replacement_value_cents,"
            " deposit_cents, daily_overdue_fee_cents, condition, status, notes,"
            " created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned,
                label,
                category,
                value,
                deposit,
                daily,
                condition,
                status,
                notes.strip(),
                actor,
                stamp,
                stamp,
            ),
        )
        tool_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="tool.added",
            entity="tool",
            entity_id=tool_id,
            detail={"code": cleaned, "category": category},
        )
        return get_tool(store, tool_id)
