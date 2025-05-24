"""Exhibition entries: a finished piece offered for the show.

One live entry per piece. The entry fee is charged on acceptance,
not on entry, so a rejected piece costs its maker nothing; closing
or cancelling the show refunds fees for pieces that never showed.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.query import ClauseBuilder, get_or_404, page_clause
from kilnkeeper.store import Store

STATUSES = ("entered", "accepted", "rejected", "withdrawn", "sold", "returned")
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
