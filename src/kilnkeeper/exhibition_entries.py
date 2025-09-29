"""Exhibition entries: a finished piece offered for the show.

One live entry per piece. The entry fee is charged on acceptance,
not on entry, so a rejected piece costs its maker nothing; closing
or cancelling the show refunds fees for pieces that never showed.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.billing import create_charge, get_charge
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.exhibitions import get_exhibition
from kilnkeeper.pieces import get_piece
from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

STATUSES = (
    "entered",
    "accepted",
    "rejected",
    "withdrawn",
    "sold",
    "returned",
    "waitlisted",
)
SHOWABLE_STATES = ("glaze_fired", "ready", "picked_up")


@dataclass(frozen=True)
class ExhibitionEntry:
    id: int
    exhibition_id: int
    piece_id: int
    member_id: int
    asking_price_cents: int
    status: str
    fee_charge_id: int | None
    award_label: str
    award_rank: int | None
    judge_name: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "exhibition_id": self.exhibition_id,
            "piece_id": self.piece_id,
            "member_id": self.member_id,
            "asking_price_cents": self.asking_price_cents,
            "status": self.status,
            "fee_charge_id": self.fee_charge_id,
            "award_label": self.award_label,
            "award_rank": self.award_rank,
            "judge_name": self.judge_name,
        }


def _from_row(row: sqlite3.Row) -> ExhibitionEntry:
    return ExhibitionEntry(
        id=int(row["id"]),
        exhibition_id=int(row["exhibition_id"]),
        piece_id=int(row["piece_id"]),
        member_id=int(row["member_id"]),
        asking_price_cents=int(row["asking_price_cents"]),
        status=str(row["status"]),
        fee_charge_id=row["fee_charge_id"],
        award_label=str(row["award_label"]),
        award_rank=row["award_rank"],
        judge_name=str(row["judge_name"]),
    )


def get_entry(store: Store, entry_id: int) -> ExhibitionEntry:
    return _from_row(get_or_404(store, "exhibition entry", entry_id))


def list_entries(
    store: Store,
    *,
    exhibition_id: int | None = None,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[ExhibitionEntry]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    builder.eq("exhibition_id", exhibition_id)
    page, page_params = page_clause(limit, offset)
    rows = store.all(
        f"SELECT * FROM exhibition_entries{builder.where()} ORDER BY id{page}",
        [*builder.params, *page_params],
    )
    return [_from_row(row) for row in rows]


def add_entry(
    store: Store,
    *,
    exhibition_id: int,
    piece_id: int,
    asking_price_cents: int,
    actor: str,
) -> ExhibitionEntry:
    actor = require_actor(actor)
    if asking_price_cents <= 0:
        raise ValidationError("asking price must be positive")
    with store.transaction():
        show = get_exhibition(store, exhibition_id)
        if show.status not in ("draft", "open"):
            raise ConflictError(f"a {show.status} exhibition takes no entries")
        piece = get_piece(store, piece_id)
        if piece.state not in SHOWABLE_STATES:
            raise ConflictError(
                f"piece {piece_id} is {piece.state}; only finished pieces can be entered",
                details={"piece_id": piece_id, "state": piece.state},
            )
        live = store.one(
            "SELECT id FROM exhibition_entries WHERE piece_id = ?"
            " AND status IN ('entered', 'accepted', 'waitlisted')",
            (piece_id,),
        )
        if live is not None:
            raise ConflictError(
                f"piece {piece_id} already has live entry {int(live['id'])}",
                details={"piece_id": piece_id, "entry_id": int(live["id"])},
            )
        stamp = format_instant(now_utc())
        cursor = store.execute(
            "INSERT INTO exhibition_entries (exhibition_id, piece_id, member_id,"
            " asking_price_cents, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (exhibition_id, piece_id, piece.member_id, asking_price_cents, actor, stamp, stamp),
        )
        entry_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="exhibition_entry.added",
            entity="exhibition_entry",
            entity_id=entry_id,
            detail={"exhibition_id": exhibition_id, "piece_id": piece_id},
        )
        return get_entry(store, entry_id)


def _set_entry_status(
    store: Store, entry_id: int, *, actor: str, status: str, allowed: tuple[str, ...]
) -> ExhibitionEntry:

    actor = require_actor(actor)
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status not in allowed:
            raise StateTransitionError(
                f"a {entry.status} entry cannot become {status}",
                details={"entry_id": entry_id, "from": entry.status},
            )
        store.execute(
            "UPDATE exhibition_entries SET status = ?, updated_at = ? WHERE id = ?",
            (status, format_instant(now_utc()), entry_id),
        )
        store.audit(
            actor=actor,
            action=f"exhibition_entry.{status}",
            entity="exhibition_entry",
            entity_id=entry_id,
            detail={"exhibition_id": entry.exhibition_id},
        )
        return get_entry(store, entry_id)


def reject_entry(store: Store, entry_id: int, *, actor: str) -> ExhibitionEntry:
    return _set_entry_status(store, entry_id, actor=actor, status="rejected", allowed=("entered",))


def withdraw_entry(store: Store, entry_id: int, *, actor: str) -> ExhibitionEntry:
    with store.transaction():
        entry = get_entry(store, entry_id)
        withdrawn = _set_entry_status(
            store,
            entry_id,
            actor=actor,
            status="withdrawn",
            allowed=("entered", "accepted", "waitlisted"),
        )
        if entry.status == "accepted":
            refund_entry_fee(store, entry, actor=actor, reason="entry withdrawn")
            promote_waitlisted(store, entry.exhibition_id, actor=actor)
        return withdrawn


def return_entry(store: Store, entry_id: int, *, actor: str) -> ExhibitionEntry:
    with store.transaction():
        entry = get_entry(store, entry_id)
        returned = _set_entry_status(
            store, entry_id, actor=actor, status="returned", allowed=("accepted",)
        )
        # The freed place goes to the waitlist head, fee charged then.
        promote_waitlisted(store, entry.exhibition_id, actor=actor)
        return returned


def accept_entry(store: Store, entry_id: int, *, actor: str) -> ExhibitionEntry:
    """Accept an entry and charge the show's entry fee once."""

    actor = require_actor(actor)
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "entered":
            raise StateTransitionError(
                f"a {entry.status} entry cannot be accepted",
                details={"entry_id": entry_id, "from": entry.status},
            )
        show = get_exhibition(store, entry.exhibition_id)
        if show.status not in ("draft", "open"):
            raise ConflictError(f"a {show.status} exhibition accepts no entries")
        if show.max_entries is not None:
            accepted = store.scalar(
                "SELECT COUNT(*) FROM exhibition_entries"
                " WHERE exhibition_id = ? AND status = 'accepted'",
                (show.id,),
            )
            if isinstance(accepted, int) and accepted >= show.max_entries:
                store.execute(
                    "UPDATE exhibition_entries SET status = 'waitlisted',"
                    " updated_at = ? WHERE id = ?",
                    (format_instant(now_utc()), entry_id),
                )
                store.audit(
                    actor=actor,
                    action="exhibition_entry.waitlisted",
                    entity="exhibition_entry",
                    entity_id=entry_id,
                    detail={"exhibition_id": show.id, "max_entries": show.max_entries},
                )
                return get_entry(store, entry_id)
        fee_charge_id = entry.fee_charge_id
        if show.entry_fee_cents > 0:
            charge = create_charge(
                store,
                member_id=entry.member_id,
                kind="exhibition",
                amount_cents=show.entry_fee_cents,
                description=f"Entry fee for {show.name}",
                actor=actor,
                source_type="exhibition_entry",
                source_id=entry_id,
            )
            fee_charge_id = charge.id
        store.execute(
            "UPDATE exhibition_entries SET status = 'accepted', fee_charge_id = ?,"
            " updated_at = ? WHERE id = ?",
            (fee_charge_id, format_instant(now_utc()), entry_id),
        )
        store.audit(
            actor=actor,
            action="exhibition_entry.accepted",
            entity="exhibition_entry",
            entity_id=entry_id,
            detail={"exhibition_id": entry.exhibition_id, "fee_cents": show.entry_fee_cents},
        )
        return get_entry(store, entry_id)


def refund_entry_fee(store: Store, entry: ExhibitionEntry, *, actor: str, reason: str) -> int:
    """Credit back a charged entry fee; idempotent per entry."""

    if entry.fee_charge_id is None:
        return 0
    charge = get_charge(store, entry.fee_charge_id)
    if charge.is_voided:
        return 0
    create_charge(
        store,
        member_id=entry.member_id,
        kind="adjustment",
        amount_cents=-charge.amount_cents,
        description=f"Entry fee refund: {reason}",
        actor=actor,
        source_type="exhibition_entry_refund",
        source_id=entry.id,
    )
    return charge.amount_cents


def judge_entry(
    store: Store,
    entry_id: int,
    *,
    actor: str,
    judge_name: str,
    award_label: str,
    award_rank: int | None = None,
    replace: bool = False,
) -> ExhibitionEntry:
    """Record an award on an accepted entry while the show is open.

    Re-judging an already-awarded entry needs replace=True so an
    award is never silently overwritten; a rank stays taken even
    after its holder sells or is returned.
    """
    actor = require_actor(actor)
    if not judge_name.strip() or not award_label.strip():
        raise ValidationError("judging needs a judge name and an award label")
    if award_rank is not None and award_rank < 1:
        raise ValidationError("award rank must be at least 1")
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status != "accepted":
            raise ConflictError(f"a {entry.status} entry cannot be judged")
        show = get_exhibition(store, entry.exhibition_id)
        if show.status != "open":
            raise ConflictError(f"judging needs an open exhibition, not {show.status}")
        if entry.award_label and not replace:
            raise ConflictError(
                f"entry {entry_id} already holds award {entry.award_label!r};"
                " pass replace to re-judge",
                details={"entry_id": entry_id, "award_label": entry.award_label},
            )
        if award_rank is not None:
            clash = store.one(
                "SELECT id FROM exhibition_entries WHERE exhibition_id = ?"
                " AND award_rank = ? AND id != ?"
                " AND status IN ('accepted', 'sold', 'returned')",
                (entry.exhibition_id, award_rank, entry_id),
            )
            if clash is not None:
                raise ConflictError(
                    f"rank {award_rank} already awarded to entry {int(clash['id'])}",
                    details={"entry_id": int(clash["id"]), "award_rank": award_rank},
                )
        store.execute(
            "UPDATE exhibition_entries SET judge_name = ?, award_label = ?,"
            " award_rank = ?, updated_at = ? WHERE id = ?",
            (
                judge_name.strip(),
                award_label.strip(),
                award_rank,
                format_instant(now_utc()),
                entry_id,
            ),
        )
        store.audit(
            actor=actor,
            action="exhibition_entry.judged",
            entity="exhibition_entry",
            entity_id=entry_id,
            detail={"award_label": award_label.strip(), "award_rank": award_rank},
        )
        return get_entry(store, entry_id)


def update_asking_price(
    store: Store, entry_id: int, *, asking_price_cents: int, actor: str
) -> ExhibitionEntry:
    actor = require_actor(actor)
    if asking_price_cents <= 0:
        raise ValidationError("asking price must be positive")
    with store.transaction():
        entry = get_entry(store, entry_id)
        if entry.status not in ("entered", "accepted"):
            raise ConflictError(f"a {entry.status} entry cannot change price")
        store.execute(
            "UPDATE exhibition_entries SET asking_price_cents = ?, updated_at = ? WHERE id = ?",
            (asking_price_cents, format_instant(now_utc()), entry_id),
        )
        store.audit(
            actor=actor,
            action="exhibition_entry.price_updated",
            entity="exhibition_entry",
            entity_id=entry_id,
            detail={"asking_price_cents": asking_price_cents},
        )
        return get_entry(store, entry_id)


def promote_waitlisted(store: Store, exhibition_id: int, *, actor: str) -> ExhibitionEntry | None:
    """Accept waitlisted entries while places are free, head first.

    A closed or cancelled show promotes nobody — the place is gone,
    not free — and returning None there lets withdraw/return of a
    live entry succeed instead of rolling back on the promotion.
    """
    actor = require_actor(actor)
    with store.transaction():
        show = get_exhibition(store, exhibition_id)
        if show.status not in ("draft", "open"):
            return None
        promoted: ExhibitionEntry | None = None
        while True:
            if show.max_entries is not None:
                accepted = store.scalar(
                    "SELECT COUNT(*) FROM exhibition_entries"
                    " WHERE exhibition_id = ? AND status = 'accepted'",
                    (exhibition_id,),
                )
                if isinstance(accepted, int) and accepted >= show.max_entries:
                    return promoted
            head = store.one(
                "SELECT id FROM exhibition_entries WHERE exhibition_id = ?"
                " AND status = 'waitlisted' ORDER BY id LIMIT 1",
                (exhibition_id,),
            )
            if head is None:
                return promoted
            entry_id = int(head["id"])
            store.execute(
                "UPDATE exhibition_entries SET status = 'entered', updated_at = ? WHERE id = ?",
                (format_instant(now_utc()), entry_id),
            )
            promoted = accept_entry(store, entry_id, actor=actor)
            store.audit(
                actor=actor,
                action="exhibition_entry.promoted",
                entity="exhibition_entry",
                entity_id=entry_id,
                detail={"exhibition_id": exhibition_id},
            )
