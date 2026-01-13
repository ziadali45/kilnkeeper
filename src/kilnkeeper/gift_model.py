"""Gift card record, bearer-code handling and read queries.

Split from :mod:`kilnkeeper.gift_cards` (ledger writes);
``gift_cards`` re-exports these names. Codes are stored only as a
SHA-256 hash plus the last four characters.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from kilnkeeper.errors import NotFoundError, ValidationError
from kilnkeeper.store import Store
from kilnkeeper.timewin import parse_instant

STATUSES = ("active", "frozen", "voided", "replaced")
ISSUE_METHODS = (
    "cash",
    "card",
    "transfer",
    "other",
    "on_account",
    "comp",
    "refund",
    "replacement",
)
# Methods a desk may issue directly; refund/replacement cards are
# minted only by their own flows, never by direct issuance.
DIRECT_ISSUE_METHODS = ISSUE_METHODS[:6]
EVENT_KINDS = ("issue", "reload", "redeem", "reversal", "expire", "void", "adjust")
# Crockford-style alphabet: no 0/O/1/I/L lookalikes.
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


@dataclass(frozen=True)
class GiftCard:
    id: int
    code_last4: str
    status: str
    face_cents: int
    purchaser_member_id: int | None
    recipient_member_id: int | None
    recipient_name: str
    issue_method: str
    issue_reference: str
    issue_charge_id: int | None
    issued_by: str
    issued_at: str
    expires_at: str | None
    replaced_by_card_id: int | None
    note: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "code_last4": self.code_last4,
            "status": self.status,
            "face_cents": self.face_cents,
            "purchaser_member_id": self.purchaser_member_id,
            "recipient_member_id": self.recipient_member_id,
            "recipient_name": self.recipient_name,
            "issue_method": self.issue_method,
            "issue_reference": self.issue_reference,
            "issue_charge_id": self.issue_charge_id,
            "issued_by": self.issued_by,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "replaced_by_card_id": self.replaced_by_card_id,
            "note": self.note,
        }


def _check_char(body: str) -> str:
    total = sum(_ALPHABET.index(char) * (index + 1) for index, char in enumerate(body))
    return _ALPHABET[total % len(_ALPHABET)]


def generate_code() -> str:
    body = "".join(secrets.choice(_ALPHABET) for _ in range(15))
    raw = body + _check_char(body)
    return "-".join(raw[index : index + 4] for index in range(0, 16, 4))


def normalise_code(code: str) -> str:
    raw = "".join(code.split()).replace("-", "").upper()
    if len(raw) != 16 or any(char not in _ALPHABET for char in raw):
        raise NotFoundError("no gift card matches that code")
    if _check_char(raw[:15]) != raw[15]:
        raise NotFoundError("no gift card matches that code")
    return raw


def code_hash(code: str) -> str:
    return hashlib.sha256(normalise_code(code).encode()).hexdigest()


def effective_status(card: GiftCard, balance_cents: int, *, now: datetime) -> str:
    if card.status != "active":
        return card.status
    if card.expires_at is not None and parse_instant(card.expires_at) <= now:
        return "expired"
    if balance_cents <= 0:
        return "depleted"
    return "active"


def card_from_row(row: sqlite3.Row) -> GiftCard:
    return GiftCard(
        id=int(row["id"]),
        code_last4=str(row["code_last4"]),
        status=str(row["status"]),
        face_cents=int(row["face_cents"]),
        purchaser_member_id=row["purchaser_member_id"],
        recipient_member_id=row["recipient_member_id"],
        recipient_name=str(row["recipient_name"]),
        issue_method=str(row["issue_method"]),
        issue_reference=str(row["issue_reference"]),
        issue_charge_id=row["issue_charge_id"],
        issued_by=str(row["issued_by"]),
        issued_at=str(row["issued_at"]),
        expires_at=row["expires_at"],
        replaced_by_card_id=row["replaced_by_card_id"],
        note=str(row["note"]),
    )


def get_card(store: Store, card_id: int) -> GiftCard:
    row = store.one("SELECT * FROM gift_cards WHERE id = ?", (card_id,))
    if row is None:
        raise ValidationError(f"no gift card with id {card_id}")
    return card_from_row(row)


def get_card_by_code(store: Store, code: str) -> GiftCard:
    row = store.one("SELECT * FROM gift_cards WHERE code_hash = ?", (code_hash(code),))
    if row is None:
        raise NotFoundError("no gift card matches that code")
    return card_from_row(row)


@dataclass(frozen=True)
class GiftCardEvent:
    id: int
    gift_card_id: int
    kind: str
    amount_cents: int
    source_type: str | None
    source_id: int | None
    payment_id: int | None
    note: str
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "gift_card_id": self.gift_card_id,
            "kind": self.kind,
            "amount_cents": self.amount_cents,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "payment_id": self.payment_id,
            "note": self.note,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }


def _event_from_row(row: sqlite3.Row) -> GiftCardEvent:
    return GiftCardEvent(
        id=int(row["id"]),
        gift_card_id=int(row["gift_card_id"]),
        kind=str(row["kind"]),
        amount_cents=int(row["amount_cents"]),
        source_type=row["source_type"],
        source_id=row["source_id"],
        payment_id=row["payment_id"],
        note=str(row["note"]),
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
    )
