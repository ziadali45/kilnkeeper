"""Tool records and read queries: catalogue and loans."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass

from kilnkeeper.money import format_cents
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

CATEGORIES = (
    "hand_tool",
    "wheel_accessory",
    "kiln_accessory",
    "safety",
    "measuring",
    "glazing",
    "other",
)
CONDITIONS = ("good", "fair", "damaged", "broken")
TOOL_STATUSES = ("available", "on_loan", "out_of_service", "lost", "retired")
LOAN_STATUSES = ("open", "returned", "lost")
MAX_OPEN_PER_MEMBER = 5
MAX_LOAN_DAYS = 30
DEFAULT_LOAN_DAYS = 7


@dataclass(frozen=True)
class Tool:
    id: int
    code: str
    name: str
    category: str
    replacement_value_cents: int
    deposit_cents: int
    daily_overdue_fee_cents: int
    condition: str
    status: str
    status_note: str
    notes: str

    def to_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "replacement_value": format_cents(self.replacement_value_cents),
            "deposit": format_cents(self.deposit_cents),
            "daily_overdue_fee": format_cents(self.daily_overdue_fee_cents),
        }


def _tool_from_row(row: sqlite3.Row) -> Tool:
    return Tool(
        id=int(row["id"]),
        code=str(row["code"]),
        name=str(row["name"]),
        category=str(row["category"]),
        replacement_value_cents=int(row["replacement_value_cents"]),
        deposit_cents=int(row["deposit_cents"]),
        daily_overdue_fee_cents=int(row["daily_overdue_fee_cents"]),
        condition=str(row["condition"]),
        status=str(row["status"]),
        status_note=str(row["status_note"]),
        notes=str(row["notes"]),
    )


def get_tool(store: Store, tool_id: int) -> Tool:
    return _tool_from_row(get_or_404(store, "tool", tool_id))


def find_tool_by_code(store: Store, code: str) -> Tool | None:
    row = store.one("SELECT * FROM tools WHERE code = ?", (code.strip().upper(),))
    return None if row is None else _tool_from_row(row)


def list_tools(
    store: Store,
    *,
    category: str | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Tool]:
    builder = ClauseBuilder().choice("category", category, CATEGORIES)
    builder.choice("status", status, TOOL_STATUSES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM tools{builder.where()} ORDER BY code, id{page}",
        [*builder.params, *page_params],
    )
    return [_tool_from_row(row) for row in rows]


@dataclass(frozen=True)
class ToolLoan:
    id: int
    tool_id: int
    member_id: int
    status: str
    checked_out_at: str
    due_at: str
    returned_at: str | None
    condition_out: str
    condition_in: str | None
    deposit_cents: int
    daily_overdue_fee_cents: int
    replacement_value_cents: int
    overdue_days: int
    overdue_fee_cents: int
    damage_fee_cents: int
    notes: str
    write_off_reason: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _loan_from_row(row: sqlite3.Row) -> ToolLoan:
    return ToolLoan(
        id=int(row["id"]),
        tool_id=int(row["tool_id"]),
        member_id=int(row["member_id"]),
        status=str(row["status"]),
        checked_out_at=str(row["checked_out_at"]),
        due_at=str(row["due_at"]),
        returned_at=row["returned_at"],
        condition_out=str(row["condition_out"]),
        condition_in=row["condition_in"],
        deposit_cents=int(row["deposit_cents"]),
        daily_overdue_fee_cents=int(row["daily_overdue_fee_cents"]),
        replacement_value_cents=int(row["replacement_value_cents"]),
        overdue_days=int(row["overdue_days"]),
        overdue_fee_cents=int(row["overdue_fee_cents"]),
        damage_fee_cents=int(row["damage_fee_cents"]),
        notes=str(row["notes"]),
        write_off_reason=str(row["write_off_reason"]),
    )


def get_loan(store: Store, loan_id: int) -> ToolLoan:
    return _loan_from_row(get_or_404(store, "tool loan", loan_id))


def list_loans(
    store: Store,
    *,
    tool_id: int | None = None,
    member_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[ToolLoan]:
    builder = ClauseBuilder().eq("tool_id", tool_id).eq("member_id", member_id)
    builder.choice("status", status, LOAN_STATUSES)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM tool_loans{builder.where()} ORDER BY checked_out_at, id{page}",
        [*builder.params, *page_params],
    )
    return [_loan_from_row(row) for row in rows]


def open_loan_for_tool(store: Store, tool_id: int) -> ToolLoan | None:
    row = store.one("SELECT * FROM tool_loans WHERE tool_id = ? AND status = 'open'", (tool_id,))
    return None if row is None else _loan_from_row(row)
