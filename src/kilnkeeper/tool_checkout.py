"""Tool checkout and extension."""

from __future__ import annotations

from datetime import datetime, timedelta

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.members import get_member
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant
from kilnkeeper.tool_model import (
    DEFAULT_LOAN_DAYS,
    MAX_LOAN_DAYS,
    MAX_OPEN_PER_MEMBER,
    ToolLoan,
    get_loan,
    get_tool,
)


def _member_open_loans(store: Store, member_id: int) -> list[tuple[int, str]]:
    rows = store.all(
        "SELECT id, due_at FROM tool_loans"
        " WHERE member_id = ? AND status = 'open' ORDER BY due_at, id",
        (member_id,),
    )
    return [(int(row["id"]), str(row["due_at"])) for row in rows]


def checkout(
    store: Store,
    tool_id: int,
    member_id: int,
    *,
    actor: str,
    due_at: datetime | None = None,
    now: datetime | None = None,
    notes: str = "",
) -> ToolLoan:
    actor = require_actor(actor)
    moment = now or now_utc()
    due = due_at or moment + timedelta(days=DEFAULT_LOAN_DAYS)
    if due <= moment:
        raise ValidationError("due_at must be after checkout")
    if due > moment + timedelta(days=MAX_LOAN_DAYS):
        raise ValidationError(f"loans run at most {MAX_LOAN_DAYS} days")
    with store.transaction():
        tool = get_tool(store, tool_id)
        member = get_member(store, member_id)
        if member.status == "left":
            raise ConflictError(f"member {member_id} has left the studio")
        if tool.status != "available":
            raise ConflictError(
                f"tool {tool.code} is {tool.status}", details={"status": tool.status}
            )
        open_loans = _member_open_loans(store, member_id)
        if len(open_loans) >= MAX_OPEN_PER_MEMBER:
            raise ConflictError(f"member already has {MAX_OPEN_PER_MEMBER} tools on loan")
        for loan_id, loan_due in open_loans:
            if parse_instant(loan_due) < moment:
                raise ConflictError(
                    "return the overdue tool before borrowing another", details={"loan_id": loan_id}
                )
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO tool_loans (tool_id, member_id, checked_out_at, due_at,"
            " condition_out, deposit_cents, daily_overdue_fee_cents,"
            " replacement_value_cents, notes, checked_out_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tool_id,
                member_id,
                stamp,
                format_instant(due),
                tool.condition,
                tool.deposit_cents,
                tool.daily_overdue_fee_cents,
                tool.replacement_value_cents,
                notes.strip(),
                actor,
                stamp,
                stamp,
            ),
        )
        loan_id = int(cursor.lastrowid or 0)
        store.execute(
            "UPDATE tools SET status = 'on_loan', updated_at = ? WHERE id = ?", (stamp, tool_id)
        )
        if tool.deposit_cents > 0:
            create_charge(
                store,
                member_id=member_id,
                kind="tool",
                amount_cents=tool.deposit_cents,
                actor=actor,
                description=f"Tool deposit {tool.code}",
                source_type="tool_loan_deposit",
                source_id=loan_id,
            )
        store.audit(
            actor=actor,
            action="tool_loan.checked_out",
            entity="tool_loan",
            entity_id=loan_id,
            detail={"tool_id": tool_id, "member_id": member_id},
        )
        return get_loan(store, loan_id)


def extend_loan(store: Store, loan_id: int, *, new_due_at: datetime, actor: str) -> ToolLoan:
    actor = require_actor(actor)
    with store.transaction():
        loan = get_loan(store, loan_id)
        if loan.status != "open":
            raise StateTransitionError(f"loan {loan_id} is {loan.status}")
        if new_due_at <= parse_instant(loan.due_at):
            raise ValidationError("new due date must be after the current due date")
        limit = parse_instant(loan.checked_out_at) + timedelta(days=MAX_LOAN_DAYS)
        if new_due_at > limit:
            raise ConflictError(f"loans run at most {MAX_LOAN_DAYS} days from checkout")
        store.execute(
            "UPDATE tool_loans SET due_at = ?, updated_at = ? WHERE id = ?",
            (format_instant(new_due_at), format_instant(now_utc()), loan_id),
        )
        store.audit(
            actor=actor,
            action="tool_loan.extended",
            entity="tool_loan",
            entity_id=loan_id,
            detail={"from_due_at": loan.due_at, "to_due_at": format_instant(new_due_at)},
        )
        return get_loan(store, loan_id)
