"""Custom commissions: quoted work for a client member.

Lifecycle: quoted -> accepted -> in_progress -> ready -> delivered,
or cancelled with a settlement. Terms (deposit, nonrefundable share,
cancellation fee) snapshot at creation. Money moves through billing:
deposit charged at acceptance, milestones when completed, the
remainder at ready, so billed equals the total at delivery.
"""

from __future__ import annotations

from kilnkeeper.billing import create_charge
from kilnkeeper.commission_admin import create_commission as create_commission  # re-export
from kilnkeeper.commission_admin import list_commissions as list_commissions  # re-export
from kilnkeeper.commission_admin import update_commission as update_commission  # re-export
from kilnkeeper.commission_model import (
    DISPOSITIONS,
    OPEN_STATUSES,
    STATUSES,
    Commission,
    get_commission,
)
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.pieces import get_piece, transition_piece
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

__all__ = [
    "DISPOSITIONS",
    "OPEN_STATUSES",
    "STATUSES",
    "Commission",
    "get_commission",
]


def accept_commission(store: Store, commission_id: int, *, actor: str) -> Commission:
    """Accept a quote: terms freeze and the deposit is charged."""
    actor = require_actor(actor)
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "quoted":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only quoted commissions can be accepted",
                details={"commission_id": commission_id, "status": commission.status},
            )
        row = store.one(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total"
            " FROM commission_milestones WHERE commission_id = ? AND status != 'waived'",
            (commission_id,),
        )
        milestones = int(row["total"]) if row is not None else 0
        if milestones > commission.total_price_cents - commission.deposit_due_cents:
            raise ConflictError(
                "milestones plus deposit exceed the total price",
                details={"commission_id": commission_id, "milestones_cents": milestones},
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'accepted', accepted_at = ?,"
            " updated_at = ? WHERE id = ?",
            (stamp, stamp, commission_id),
        )
        if commission.deposit_due_cents > 0:
            create_charge(
                store,
                member_id=commission.client_member_id,
                kind="commission",
                amount_cents=commission.deposit_due_cents,
                description=f"Commission deposit: {commission.title}",
                actor=actor,
                source_type="commission",
                source_id=commission_id,
            )
        store.audit(
            actor=actor,
            action="commission.accepted",
            entity="commission",
            entity_id=commission_id,
            detail={"deposit_due_cents": commission.deposit_due_cents},
        )
        return get_commission(store, commission_id)


def start_commission(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    waive_deposit: bool = False,
    waiver_reason: str = "",
) -> Commission:
    """Start work: deposit must be paid, or explicitly waived."""
    actor = require_actor(actor)
    if waive_deposit and not waiver_reason.strip():
        raise ValidationError("waiving the deposit requires a reason")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "accepted":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only accepted commissions can start",
                details={"commission_id": commission_id, "status": commission.status},
            )
        row = store.one(
            "SELECT COALESCE(SUM(p.amount_cents), 0) AS total"
            " FROM commission_payment_links l JOIN payments p ON p.id = l.payment_id"
            " WHERE l.commission_id = ? AND l.role = 'deposit'"
            " AND p.voided_at IS NULL",
            (commission_id,),
        )
        deposit_paid = int(row["total"]) if row is not None else 0
        stamp = format_instant(now_utc())
        if deposit_paid < commission.deposit_due_cents:
            if not waive_deposit:
                raise ConflictError(
                    "deposit is not paid in full; work cannot start",
                    details={
                        "commission_id": commission_id,
                        "deposit_due_cents": commission.deposit_due_cents,
                        "deposit_paid_cents": deposit_paid,
                    },
                )
            store.execute(
                "UPDATE commissions SET deposit_waived_at = ?,"
                " deposit_waiver_reason = ? WHERE id = ?",
                (stamp, waiver_reason.strip(), commission_id),
            )
        store.execute(
            "UPDATE commissions SET status = 'in_progress', updated_at = ? WHERE id = ?",
            (stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.started",
            entity="commission",
            entity_id=commission_id,
            detail={"deposit_waived": waive_deposit},
        )
        return get_commission(store, commission_id)


def billed_cents(store: Store, commission_id: int) -> int:
    """Non-voided commission charges: deposit, milestones, final,
    cancellation settlement and refund adjustment."""
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM charges"
        " WHERE voided_at IS NULL AND kind IN ('commission', 'adjustment')"
        " AND ((source_type = 'commission' AND source_id = ?)"
        "   OR (source_type = 'commission_final' AND source_id = ?)"
        "   OR (source_type = 'commission_cancellation' AND source_id = ?)"
        "   OR (source_type = 'commission_refund_payout' AND source_id = ?)"
        "   OR id IN (SELECT charge_id FROM commission_milestones"
        "             WHERE commission_id = ? AND charge_id IS NOT NULL)"
        "   OR id IN (SELECT adjustment_charge_id FROM commission_refunds"
        "             WHERE commission_id = ?"
        "             AND adjustment_charge_id IS NOT NULL))",
        (commission_id,) * 6,
    )
    return int(row["total"]) if row is not None else 0


def paid_cents(store: Store, commission_id: int) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(p.amount_cents), 0) AS total"
        " FROM commission_payment_links l JOIN payments p ON p.id = l.payment_id"
        " WHERE l.commission_id = ? AND p.voided_at IS NULL",
        (commission_id,),
    )
    return int(row["total"]) if row is not None else 0


def mark_ready(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    allow_short: bool = False,
    short_reason: str = "",
) -> Commission:
    """Mark ready: milestones settled, pieces present, final charge
    brings billed to exactly the total."""
    actor = require_actor(actor)
    if allow_short and not short_reason.strip():
        raise ValidationError("delivering short requires a reason")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "in_progress":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only in-progress work can be marked ready",
                details={"commission_id": commission_id, "status": commission.status},
            )
        pending = store.one(
            "SELECT COUNT(*) AS n FROM commission_milestones"
            " WHERE commission_id = ? AND status = 'pending'",
            (commission_id,),
        )
        if pending is not None and int(pending["n"]) > 0:
            raise ConflictError(
                "milestones are still pending; complete or waive them first",
                details={"commission_id": commission_id, "pending": int(pending["n"])},
            )
        linked = store.one(
            "SELECT COUNT(*) AS n FROM commission_pieces cp"
            " JOIN pieces p ON p.id = cp.piece_id"
            " WHERE cp.commission_id = ? AND cp.unlinked_at IS NULL"
            " AND p.state = 'ready'",
            (commission_id,),
        )
        linked_count = int(linked["n"]) if linked is not None else 0
        if linked_count < commission.quantity and not allow_short:
            raise ConflictError(
                f"only {linked_count} of {commission.quantity} pieces are ready",
                details={"commission_id": commission_id, "ready_pieces": linked_count},
            )
        final_cents = commission.total_price_cents - billed_cents(store, commission_id)
        if final_cents > 0:
            create_charge(
                store,
                member_id=commission.client_member_id,
                kind="commission",
                amount_cents=final_cents,
                description=f"Commission final balance: {commission.title}",
                actor=actor,
                source_type="commission_final",
                source_id=commission_id,
            )
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'ready', ready_at = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.ready",
            entity="commission",
            entity_id=commission_id,
            detail={"final_cents": final_cents, "allow_short": allow_short},
        )
        return get_commission(store, commission_id)


def deliver_commission(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    allow_balance_due: bool = False,
    note: str = "",
) -> Commission:
    """Hand over: balance must be settled (or audited override) and
    ready pieces move to picked_up in the same transaction."""
    actor = require_actor(actor)
    if allow_balance_due and not note.strip():
        raise ValidationError("delivering with a balance due requires a note")
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status != "ready":
            raise ConflictError(
                f"commission {commission_id} is {commission.status};"
                " only ready commissions can be delivered",
                details={"commission_id": commission_id, "status": commission.status},
            )
        billed = billed_cents(store, commission_id)
        paid = paid_cents(store, commission_id)
        if billed - paid > 0 and not allow_balance_due:
            raise ConflictError(
                "balance is still due; delivery is blocked",
                details={"commission_id": commission_id, "balance_due_cents": billed - paid},
            )
        piece_rows = store.all(
            "SELECT piece_id FROM commission_pieces WHERE commission_id = ?"
            " AND unlinked_at IS NULL ORDER BY id",
            (commission_id,),
        )
        not_picked_up: list[int] = []
        for row in piece_rows:
            piece = get_piece(store, int(row["piece_id"]))
            if piece.state == "ready":
                transition_piece(
                    store, piece.id, "picked_up", actor=actor, note="commission delivery"
                )
            else:
                not_picked_up.append(piece.id)
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'delivered', delivered_at = ?,"
            " delivery_note = ?, updated_at = ? WHERE id = ?",
            (stamp, note, stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.delivered",
            entity="commission",
            entity_id=commission_id,
            detail={
                "balance_due_cents": billed - paid,
                "override": allow_balance_due,
                "not_picked_up_piece_ids": not_picked_up,
            },
        )
        return get_commission(store, commission_id)
