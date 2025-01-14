"""Commission cancellation settlement.

Earned = retained deposit + completed milestones + cancellation fee
(when work started), capped at the total. Retained deposit is the
full deposit once work started, else its nonrefundable share. The
settlement charge brings billed to earned; any overpayment becomes
a refund row plus a negative adjustment charge.
"""

from __future__ import annotations

from dataclasses import dataclass

from kilnkeeper.billing import create_charge
from kilnkeeper.commission_money import commission_money
from kilnkeeper.commissions import DISPOSITIONS, Commission, get_commission
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.money import apply_percent
from kilnkeeper.pieces import TRANSITIONS, get_piece, transition_piece
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


@dataclass(frozen=True)
class Cancellation:
    commission: Commission
    earned_cents: int
    settlement_cents: int
    refund_due_cents: int
    disposition_outcomes: tuple[dict[str, object], ...] = ()

    def to_dict(self) -> dict[str, object]:
        payload = self.commission.to_dict()
        payload["earned_cents"] = self.earned_cents
        payload["settlement_cents"] = self.settlement_cents
        payload["refund_due_cents"] = self.refund_due_cents
        payload["disposition_outcomes"] = list(self.disposition_outcomes)
        return payload


def earned_cents(store: Store, commission: Commission) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total"
        " FROM commission_milestones WHERE commission_id = ? AND status = 'done'",
        (commission.id,),
    )
    done_total = int(row["total"]) if row is not None else 0
    started = commission.status in ("in_progress", "ready")
    if started:
        retained = commission.deposit_due_cents
        fee = apply_percent(commission.total_price_cents, commission.cancellation_fee_percent)
    else:
        retained = apply_percent(
            commission.deposit_due_cents, commission.nonrefundable_deposit_percent
        )
        fee = 0
    return min(commission.total_price_cents, retained + done_total + fee)


def cancel_commission(
    store: Store,
    commission_id: int,
    *,
    actor: str,
    reason: str,
    piece_disposition: str = "returned_as_is",
) -> Cancellation:
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("cancelling a commission requires a reason")
    if piece_disposition not in DISPOSITIONS:
        raise ValidationError(
            f"piece_disposition must be one of {DISPOSITIONS}, got {piece_disposition!r}"
        )
    with store.transaction():
        commission = get_commission(store, commission_id)
        if commission.status in ("delivered", "cancelled"):
            raise ConflictError(
                f"commission {commission_id} is {commission.status} and cannot cancel",
                details={"commission_id": commission_id, "status": commission.status},
            )
        earned = earned_cents(store, commission) if commission.status != "quoted" else 0
        money = commission_money(store, commission_id)
        settlement = earned - money.billed_cents
        settlement_charge_id = None
        if settlement != 0:
            # One settlement row brings billed to exactly earned; the
            # resulting negative balance is the refund owed.
            charge = create_charge(
                store,
                member_id=commission.client_member_id,
                kind="commission" if settlement > 0 else "adjustment",
                amount_cents=settlement,
                description=f"Commission cancellation settlement: {commission.title}",
                actor=actor,
                source_type="commission_cancellation",
                source_id=commission_id,
            )
            settlement_charge_id = charge.id
        refund_due = max(0, money.paid_cents - earned)
        if refund_due > 0:
            store.execute(
                "INSERT INTO commission_refunds (commission_id, amount_cents,"
                " adjustment_charge_id, reason, created_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    commission_id,
                    refund_due,
                    settlement_charge_id if settlement < 0 else None,
                    reason.strip(),
                    actor,
                    format_instant(now_utc()),
                ),
            )
        outcomes = _apply_disposition(store, commission, piece_disposition, actor)
        stamp = format_instant(now_utc())
        store.execute(
            "UPDATE commissions SET status = 'cancelled', cancelled_at = ?,"
            " cancel_reason = ?, piece_disposition = ?, updated_at = ? WHERE id = ?",
            (stamp, reason.strip(), piece_disposition, stamp, commission_id),
        )
        store.audit(
            actor=actor,
            action="commission.cancelled",
            entity="commission",
            entity_id=commission_id,
            detail={
                "earned_cents": earned,
                "settlement_cents": settlement,
                "refund_due_cents": refund_due,
                "piece_disposition": piece_disposition,
                "disposition_outcomes": outcomes,
            },
        )
        return Cancellation(
            commission=get_commission(store, commission_id),
            earned_cents=earned,
            settlement_cents=settlement,
            refund_due_cents=refund_due,
            disposition_outcomes=tuple(outcomes),
        )


def _apply_disposition(
    store: Store, commission: Commission, disposition: str, actor: str
) -> list[dict[str, object]]:
    rows = store.all(
        "SELECT piece_id FROM commission_pieces WHERE commission_id = ?"
        " AND unlinked_at IS NULL ORDER BY id",
        (commission.id,),
    )
    outcomes: list[dict[str, object]] = []
    for row in rows:
        piece = get_piece(store, int(row["piece_id"]))
        applied = False
        if disposition == "discard" and "discarded" in _allowed(piece.state):
            transition_piece(store, piece.id, "discarded", actor=actor, note="commission cancelled")
            applied = True
        elif disposition == "returned_as_is" and piece.state == "ready":
            transition_piece(store, piece.id, "picked_up", actor=actor, note="commission cancelled")
            applied = True
        outcomes.append({"piece_id": piece.id, "state_before": piece.state, "applied": applied})
    store.execute(
        "UPDATE commission_pieces SET unlinked_at = ?, unlink_reason = ?"
        " WHERE commission_id = ? AND unlinked_at IS NULL",
        (format_instant(now_utc()), f"commission cancelled: {disposition}", commission.id),
    )
    return outcomes


def _allowed(state: str) -> tuple[str, ...]:
    return TRANSITIONS.get(state, ())
