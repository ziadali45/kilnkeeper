"""Gift cards: stored value as a derived signed ledger.

A gift card is tender, not a price discount: it never changes a
total, tax or payout, only how an amount due is settled. Balance is
the sum of signed events; no balance column can drift. The bearer
code is shown once at issuance and stored only as a SHA-256 hash
plus its last four characters.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc, parse_instant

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


def card_balance(store: Store, card_id: int) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM gift_card_events"
        " WHERE gift_card_id = ?",
        (card_id,),
    )
    return int(row["total"]) if row is not None else 0


def card_balances(store: Store, card_ids: list[int]) -> dict[int, int]:
    """Balances for many cards in one grouped query."""
    if not card_ids:
        return {}
    placeholders = ", ".join("?" for _ in card_ids)
    rows = store.all(
        "SELECT gift_card_id, COALESCE(SUM(amount_cents), 0) AS total"
        f" FROM gift_card_events WHERE gift_card_id IN ({placeholders})"
        " GROUP BY gift_card_id",
        card_ids,
    )
    balances = {card_id: 0 for card_id in card_ids}
    for row in rows:
        balances[int(row["gift_card_id"])] = int(row["total"])
    return balances


_POSITIVE = ("issue", "reload", "reversal")
_NEGATIVE = ("redeem", "expire", "void")


def record_gift_event(
    store: Store,
    card_id: int,
    *,
    kind: str,
    amount_cents: int,
    actor: str,
    note: str = "",
    source_type: str | None = None,
    source_id: int | None = None,
    payment_id: int | None = None,
    request_id: str | None = None,
    now: datetime | None = None,
) -> GiftCardEvent:
    """One signed ledger event; balance never goes negative."""
    actor = require_actor(actor)
    if kind not in EVENT_KINDS:
        raise ValidationError(f"kind must be one of {EVENT_KINDS}, got {kind!r}")
    if amount_cents == 0:
        raise ValidationError("a gift card event of zero explains nothing; skip it")
    if kind in _POSITIVE and amount_cents < 0:
        raise ValidationError(f"a {kind} event must be positive")
    if kind in _NEGATIVE and amount_cents > 0:
        raise ValidationError(f"a {kind} event must be negative")
    if (source_type is None) != (source_id is None):
        raise ValidationError("source_type and source_id must be given together")
    request = request_id.strip() if request_id is not None else None
    if request_id is not None and not request:
        raise ValidationError("request_id must not be blank")
    with store.transaction():
        card = get_card(store, card_id)
        if kind == "reversal":
            # Returned value must land on a spendable card: follow the
            # replacement chain to its head instead of trapping the
            # refund on a replaced card liability cannot see.
            while card.status == "replaced" and card.replaced_by_card_id is not None:
                card = get_card(store, card.replaced_by_card_id)
            card_id = card.id
            if card.status == "voided":
                raise ConflictError(
                    "gift card was voided; reversal cannot credit a dead card, "
                    "refund the member another way",
                    details={"gift_card_id": card_id, "status": card.status},
                )
        if request is not None:
            prior = store.one(
                "SELECT * FROM gift_card_events WHERE gift_card_id = ? AND request_id = ?",
                (card_id, request),
            )
            if prior is not None:
                event = _event_from_row(prior)
                if event.kind != kind or event.amount_cents != amount_cents:
                    raise ConflictError(
                        "request_id was already used for a different gift card event",
                        details={"event_id": event.id, "request_id": request},
                    )
                return event
        if source_type is not None:
            prior = store.one(
                "SELECT * FROM gift_card_events WHERE source_type = ?"
                " AND source_id = ? AND gift_card_id = ? AND kind = ?",
                (source_type, source_id, card_id, kind),
            )
            if prior is not None:
                event = _event_from_row(prior)
                if event.amount_cents != amount_cents:
                    raise ConflictError(
                        "gift card event already recorded with a different amount",
                        details={"event_id": event.id},
                    )
                return event
        balance = card_balance(store, card_id)
        if balance + amount_cents < 0:
            raise ConflictError(
                "gift card balance would go negative",
                details={"balance_cents": balance, "amount_cents": amount_cents},
            )
        cursor = store.execute(
            "INSERT INTO gift_card_events (gift_card_id, kind, amount_cents,"
            " source_type, source_id, payment_id, note, created_by, created_at, request_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                card_id,
                kind,
                amount_cents,
                source_type,
                source_id,
                payment_id,
                note.strip(),
                actor,
                format_instant(now or now_utc()),
                request,
            ),
        )
        event_id = int(cursor.lastrowid or 0)
        moment = now or now_utc()
        if (
            kind == "reversal"
            and card.status in ("active", "frozen")
            and card.expires_at is not None
            and parse_instant(card.expires_at) <= moment
        ):
            # Returned value must stay spendable: a reversal onto an
            # expired card extends expiry 30 days instead of trapping it.
            store.execute(
                "UPDATE gift_cards SET expires_at = ? WHERE id = ?",
                (format_instant(moment + timedelta(days=30)), card_id),
            )
        store.audit(
            actor=actor,
            action=f"gift_card.{kind}",
            entity="gift_card",
            entity_id=card_id,
            detail={"event_id": event_id, "amount_cents": amount_cents},
        )
        row = store.one("SELECT * FROM gift_card_events WHERE id = ?", (event_id,))
        assert row is not None
        return _event_from_row(row)


def adjust_gift_card(
    store: Store,
    card_id: int,
    *,
    amount_cents: int,
    actor: str,
    note: str,
    request_id: str | None = None,
    now: datetime | None = None,
) -> GiftCardEvent:
    """Desk correction to a live card balance, signed either way.

    The note is mandatory — an unexplained balance change is how
    liability leaks — and dead cards (voided, replaced, expired)
    cannot be adjusted back to life; issue or replace instead.
    The balance floor is enforced by the ledger event itself.
    """
    actor = require_actor(actor)
    if not note.strip():
        raise ValidationError("a gift card adjustment needs a note")
    if amount_cents == 0:
        raise ValidationError("a gift card adjustment of zero explains nothing; skip it")
    with store.transaction():
        card = get_card(store, card_id)
        status = effective_status(card, card_balance(store, card_id), now=now or now_utc())
        if status not in ("active", "frozen", "depleted"):
            raise ConflictError(
                f"a {status} gift card cannot be adjusted",
                details={"gift_card_id": card_id, "status": status},
            )
        return record_gift_event(
            store,
            card_id,
            kind="adjust",
            amount_cents=amount_cents,
            actor=actor,
            note=note,
            request_id=request_id,
            now=now,
        )


def list_cards(
    store: Store,
    *,
    status: str | None = None,
    expiring_before: datetime | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[GiftCard]:

    builder = ClauseBuilder().choice("status", status, STATUSES)
    if expiring_before is not None:
        builder.raw("expires_at IS NOT NULL AND expires_at <= ?", format_instant(expiring_before))
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM gift_cards{builder.where()} ORDER BY issued_at, id{page}",
        [*builder.params, *page_params],
    )
    return [card_from_row(row) for row in rows]


def list_events(
    store: Store, card_id: int, *, limit: int | None = None, offset: int = 0
) -> list[GiftCardEvent]:

    get_card(store, card_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM gift_card_events WHERE gift_card_id = ? ORDER BY id{page}",
        [card_id, *page_params],
    )
    return [_event_from_row(row) for row in rows]


def outstanding_liability_cents(store: Store) -> int:
    row = store.one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM gift_card_events e"
        " JOIN gift_cards c ON c.id = e.gift_card_id"
        " WHERE c.status IN ('active', 'frozen')"
    )
    return int(row["total"]) if row is not None else 0
