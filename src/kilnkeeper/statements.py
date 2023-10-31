"""Member statements: the chronological ledger behind a balance."""

from __future__ import annotations

from dataclasses import dataclass

from kilnkeeper.members import get_member
from kilnkeeper.money import format_cents
from kilnkeeper.store import Store


@dataclass(frozen=True)
class StatementEntry:
    entry_type: str  # "charge" or "payment"
    entry_id: int
    kind: str
    description: str
    amount_cents: int  # signed effect on the balance; 0 when voided
    running_balance_cents: int
    created_at: str
    voided: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "entry_type": self.entry_type,
            "entry_id": self.entry_id,
            "kind": self.kind,
            "description": self.description,
            "amount_cents": self.amount_cents,
            "amount": format_cents(self.amount_cents),
            "running_balance_cents": self.running_balance_cents,
            "running_balance": format_cents(self.running_balance_cents),
            "created_at": self.created_at,
            "voided": self.voided,
        }


def member_statement(store: Store, member_id: int) -> list[StatementEntry]:
    """Charges and payments in order, with the running balance after each.

    Voided entries stay visible — a member asking "what happened to that
    charge" deserves to see it — but contribute zero to the balance.
    """
    get_member(store, member_id)
    rows = store.all(
        "SELECT 'charge' AS entry_type, id, kind, description, amount_cents,"
        " created_at, voided_at FROM charges WHERE member_id = ?"
        " UNION ALL"
        " SELECT 'payment', id, method, reference, -amount_cents, created_at, voided_at"
        " FROM payments WHERE member_id = ?"
        " ORDER BY created_at, entry_type, id",
        (member_id, member_id),
    )
    entries: list[StatementEntry] = []
    balance = 0
    for row in rows:
        voided = row["voided_at"] is not None
        effect = 0 if voided else int(row["amount_cents"])
        balance += effect
        description = str(row["description"]) or f"{row['kind']} payment"
        entries.append(
            StatementEntry(
                entry_type=str(row["entry_type"]),
                entry_id=int(row["id"]),
                kind=str(row["kind"]),
                description=description,
                amount_cents=effect,
                running_balance_cents=balance,
                created_at=str(row["created_at"]),
                voided=voided,
            )
        )
    return entries
