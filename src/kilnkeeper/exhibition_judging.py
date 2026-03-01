"""Exhibition judging and asking-price updates.

Split from :mod:`kilnkeeper.exhibition_entries` (entry lifecycle);
that module re-exports these names.
"""

from __future__ import annotations

from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.exhibition_entry_model import ExhibitionEntry, get_entry
from kilnkeeper.exhibitions import get_exhibition
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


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
        if entry.status not in ("entered", "accepted", "waitlisted"):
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
