"""Commission cancellation settlement.

Earned = retained deposit + completed milestones + cancellation fee
(when work started), capped at the total. Retained deposit is the
full deposit once work started, else its nonrefundable share. The
settlement charge brings billed to earned; any overpayment becomes
a refund row plus a negative adjustment charge.
"""

from __future__ import annotations

from dataclasses import dataclass

from kilnkeeper.commissions import Commission
from kilnkeeper.money import apply_percent
from kilnkeeper.store import Store


@dataclass(frozen=True)
class Cancellation:
    commission: Commission
    earned_cents: int
    settlement_cents: int
    refund_due_cents: int

    def to_dict(self) -> dict[str, object]:
        payload = self.commission.to_dict()
        payload["earned_cents"] = self.earned_cents
        payload["settlement_cents"] = self.settlement_cents
        payload["refund_due_cents"] = self.refund_due_cents
        return payload


def earned_cents(store: Store, commission: Commission) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total, COUNT(*) AS n"
        " FROM commission_milestones WHERE commission_id = ? AND status = 'done'",
        (commission.id,),
    )
    done_total = int(row["total"]) if row is not None else 0
    done_count = int(row["n"]) if row is not None else 0
    started = commission.status in ("in_progress", "ready") or done_count > 0
    if started:
        retained = commission.deposit_due_cents
        fee = apply_percent(commission.total_price_cents, commission.cancellation_fee_percent)
    else:
        retained = apply_percent(
            commission.deposit_due_cents, commission.nonrefundable_deposit_percent
        )
        fee = 0
    return min(commission.total_price_cents, retained + done_total + fee)
