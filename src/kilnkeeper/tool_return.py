"""Tool return, lost write-off and found refund."""

from __future__ import annotations

import math
from datetime import datetime

from kilnkeeper.billing import create_charge
from kilnkeeper.errors import StateTransitionError, ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant
from kilnkeeper.tool_model import CONDITIONS, ToolLoan, get_loan, get_tool


def overdue_days(due_at: datetime, moment: datetime) -> int:
    """Started 24-hour periods past due; exactly at due is zero."""
    if moment <= due_at:
        return 0
    return math.ceil((moment - due_at).total_seconds() / 86400)


def overdue_fee_cents(loan: ToolLoan, moment: datetime) -> tuple[int, int]:
    days = overdue_days(parse_instant(loan.due_at), moment)
    fee = min(days * loan.daily_overdue_fee_cents, loan.replacement_value_cents)
    return days, fee


def return_loan(
    store: Store,
    loan_id: int,
    *,
    actor: str,
    condition_in: str,
    damage_fee_cents: int = 0,
    now: datetime | None = None,
    note: str = "",
) -> ToolLoan:
    actor = require_actor(actor)
    moment = now or now_utc()
    if condition_in not in CONDITIONS:
        raise ValidationError(f"condition must be one of {CONDITIONS}, got {condition_in!r}")
    if isinstance(damage_fee_cents, bool) or not isinstance(damage_fee_cents, int):
        raise ValidationError("damage_fee_cents must be an integer number of cents")
    if damage_fee_cents < 0:
        raise ValidationError("damage_fee_cents must not be negative")
    with store.transaction():
        loan = get_loan(store, loan_id)
        if loan.status != "open":
            raise StateTransitionError(f"loan {loan_id} is {loan.status}")
        if moment < parse_instant(loan.checked_out_at):
            raise ValidationError("return time is before checkout")
        if damage_fee_cents > loan.replacement_value_cents:
            raise ValidationError("damage fee must not exceed replacement value")
        worsened = condition_in in ("damaged", "broken") and loan.condition_out not in (
            "damaged",
            "broken",
        )
        if (damage_fee_cents > 0 or worsened) and not note.strip():
            raise ValidationError("damage needs a note explaining it")
        tool = get_tool(store, loan.tool_id)
        days, fee = overdue_fee_cents(loan, moment)
        stamp = format_instant(moment)
        store.execute(
            "UPDATE tool_loans SET status = 'returned', returned_at = ?,"
            " condition_in = ?, overdue_days = ?, overdue_fee_cents = ?,"
            " damage_fee_cents = ?, returned_by = ?, notes = ?, updated_at = ?"
            " WHERE id = ?",
            (
                stamp,
                condition_in,
                days,
                fee,
                damage_fee_cents,
                actor,
                note.strip() or loan.notes,
                stamp,
                loan_id,
            ),
        )
        tool_status = "out_of_service" if condition_in in ("damaged", "broken") else "available"
        store.execute(
            "UPDATE tools SET status = ?, condition = ?, updated_at = ? WHERE id = ?",
            (tool_status, condition_in, stamp, loan.tool_id),
        )
        _settle_return(store, loan, tool.code, fee, damage_fee_cents, actor=actor)
        store.audit(
            actor=actor,
            action="tool_loan.returned",
            entity="tool_loan",
            entity_id=loan_id,
            detail={
                "overdue_days": days,
                "overdue_fee_cents": fee,
                "damage_fee_cents": damage_fee_cents,
            },
        )
        return get_loan(store, loan_id)


def _settle_return(
    store: Store,
    loan: ToolLoan,
    code: str,
    overdue_fee: int,
    damage_fee: int,
    *,
    actor: str,
) -> None:
    if overdue_fee > 0:
        create_charge(
            store,
            member_id=loan.member_id,
            kind="tool",
            amount_cents=overdue_fee,
            actor=actor,
            description=f"Tool {code} overdue fee",
            source_type="tool_loan_overdue",
            source_id=loan.id,
        )
    if damage_fee > 0:
        create_charge(
            store,
            member_id=loan.member_id,
            kind="tool",
            amount_cents=damage_fee,
            actor=actor,
            description=f"Tool {code} damage fee",
            source_type="tool_loan_damage",
            source_id=loan.id,
        )
    if loan.deposit_cents > 0:
        create_charge(
            store,
            member_id=loan.member_id,
            kind="adjustment",
            amount_cents=-loan.deposit_cents,
            actor=actor,
            description=f"Tool deposit refund {code}",
            source_type="tool_loan_deposit_refund",
            source_id=loan.id,
        )


def mark_lost(
    store: Store,
    loan_id: int,
    *,
    actor: str,
    reason: str,
    now: datetime | None = None,
) -> ToolLoan:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("writing off a tool needs a reason")
    moment = now or now_utc()
    with store.transaction():
        loan = get_loan(store, loan_id)
        if loan.status != "open":
            raise StateTransitionError(f"loan {loan_id} is {loan.status}")
        tool = get_tool(store, loan.tool_id)
        stamp = format_instant(moment)
        store.execute(
            "UPDATE tool_loans SET status = 'lost', lost_at = ?, lost_by = ?,"
            " write_off_reason = ?, updated_at = ? WHERE id = ?",
            (stamp, actor, reason.strip(), stamp, loan_id),
        )
        store.execute(
            "UPDATE tools SET status = 'lost', status_note = ?, updated_at = ? WHERE id = ?",
            (reason.strip(), stamp, loan.tool_id),
        )
        create_charge(
            store,
            member_id=loan.member_id,
            kind="tool",
            amount_cents=loan.replacement_value_cents,
            actor=actor,
            description=f"Tool {tool.code} replacement",
            source_type="tool_loan_lost",
            source_id=loan_id,
        )
        if loan.deposit_cents > 0:
            create_charge(
                store,
                member_id=loan.member_id,
                kind="adjustment",
                amount_cents=-loan.deposit_cents,
                actor=actor,
                description=f"Tool deposit refund {tool.code}",
                source_type="tool_loan_deposit_refund",
                source_id=loan_id,
            )
        store.audit(
            actor=actor,
            action="tool_loan.lost",
            entity="tool_loan",
            entity_id=loan_id,
            detail={"reason": reason.strip()},
        )
        return get_loan(store, loan_id)


def mark_found(
    store: Store, tool_id: int, *, actor: str, condition: str, note: str = ""
) -> ToolLoan:
    actor = require_actor(actor)
    if condition not in CONDITIONS:
        raise ValidationError(f"condition must be one of {CONDITIONS}, got {condition!r}")
    with store.transaction():
        tool = get_tool(store, tool_id)
        if tool.status != "lost":
            raise StateTransitionError(f"tool {tool.code} is {tool.status}, not lost")
        row = store.one(
            "SELECT id FROM tool_loans WHERE tool_id = ? AND status = 'lost'"
            " ORDER BY id DESC LIMIT 1",
            (tool_id,),
        )
        if row is None:
            raise StateTransitionError(f"tool {tool.code} has no lost loan to refund")
        loan = get_loan(store, int(row["id"]))
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE tools SET status = 'out_of_service', condition = ?,"
            " status_note = ?, updated_at = ? WHERE id = ?",
            (condition, note.strip(), stamp, tool_id),
        )
        create_charge(
            store,
            member_id=loan.member_id,
            kind="adjustment",
            amount_cents=-loan.replacement_value_cents,
            actor=actor,
            description=f"Tool {tool.code} found, replacement refunded",
            source_type="tool_loan_lost_refund",
            source_id=loan.id,
        )
        store.audit(
            actor=actor,
            action="tool.found",
            entity="tool",
            entity_id=tool_id,
            detail={"loan_id": loan.id},
        )
        return loan
