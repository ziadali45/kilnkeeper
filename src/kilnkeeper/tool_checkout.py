"""Tool checkout and extension."""

from __future__ import annotations

from kilnkeeper.store import Store


def _member_open_loans(store: Store, member_id: int) -> list[tuple[int, str]]:
    rows = store.all(
        "SELECT id, due_at FROM tool_loans"
        " WHERE member_id = ? AND status = 'open' ORDER BY due_at, id",
        (member_id,),
    )
    return [(int(row["id"]), str(row["due_at"])) for row in rows]
