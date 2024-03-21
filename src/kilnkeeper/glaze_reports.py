"""Read models over glaze data: what a piece cost, what to reorder.

Piece cost separates true cost from member-paid: glaze applications at
batch cost, firing at gross fee, and the net firing fee after
membership coverage. Low stock compares each tracked material's
derived balance with its reorder threshold and estimates days of cover
from the last 90 days of consumption, so ordering is a number, not a
feeling. Both are pure reads over existing ledgers; no new storage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from kilnkeeper.materials import list_materials, stock_balance_mg
from kilnkeeper.pieces import get_piece
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

LOW_STOCK_WINDOW_DAYS = 90


@dataclass(frozen=True)
class PieceCost:
    piece_id: int
    glaze_cost_cents: int
    glaze_charged_cents: int
    firing_gross_cents: int
    firing_net_cents: int

    @property
    def total_cost_cents(self) -> int:
        """True studio cost: glaze at batch cost plus gross firing fee."""
        return self.glaze_cost_cents + self.firing_gross_cents

    @property
    def total_charged_cents(self) -> int:
        """What the member pays: marked-up glaze plus net firing fee."""
        return self.glaze_charged_cents + self.firing_net_cents

    def to_dict(self) -> dict[str, object]:
        return {
            "piece_id": self.piece_id,
            "glaze_cost_cents": self.glaze_cost_cents,
            "glaze_charged_cents": self.glaze_charged_cents,
            "firing_gross_cents": self.firing_gross_cents,
            "firing_net_cents": self.firing_net_cents,
            "total_cost_cents": self.total_cost_cents,
            "total_charged_cents": self.total_charged_cents,
        }


def _sum(store: Store, sql: str, params: tuple[object, ...]) -> int:
    total = store.scalar(sql, params)
    return total if isinstance(total, int) else 0


def piece_cost(store: Store, piece_id: int) -> PieceCost:
    get_piece(store, piece_id)
    glaze_cost = _sum(
        store,
        "SELECT COALESCE(SUM(cost_cents), 0) FROM glaze_applications"
        " WHERE piece_id = ? AND voided_at IS NULL",
        (piece_id,),
    )
    glaze_charged = _sum(
        store,
        "SELECT COALESCE(SUM(c.amount_cents), 0) FROM charges c"
        " JOIN glaze_applications a ON a.id = c.source_id"
        " WHERE c.source_type = 'glaze_application' AND c.kind = 'glaze'"
        " AND c.voided_at IS NULL AND a.piece_id = ? AND a.voided_at IS NULL",
        (piece_id,),
    )
    firing = store.one(
        "SELECT COALESCE(SUM(i.gross_fee_cents), 0) AS gross,"
        " COALESCE(SUM(i.fee_cents), 0) AS net"
        " FROM kiln_load_items i JOIN kiln_loads l ON l.id = i.load_id"
        " WHERE i.piece_id = ? AND l.state = 'unloaded'",
        (piece_id,),
    )
    return PieceCost(
        piece_id=piece_id,
        glaze_cost_cents=glaze_cost,
        glaze_charged_cents=glaze_charged,
        firing_gross_cents=int(firing["gross"]) if firing else 0,
        firing_net_cents=int(firing["net"]) if firing else 0,
    )


@dataclass(frozen=True)
class LowStockEntry:
    material_id: int
    name: str
    balance_mg: int
    reorder_threshold_mg: int
    consumed_90d_mg: int
    days_of_cover: float | None

    def to_dict(self) -> dict[str, object]:
        return {
            "material_id": self.material_id,
            "name": self.name,
            "balance_mg": self.balance_mg,
            "reorder_threshold_mg": self.reorder_threshold_mg,
            "consumed_90d_mg": self.consumed_90d_mg,
            "days_of_cover": self.days_of_cover,
        }


def low_stock_report(store: Store, *, now: datetime | None = None) -> list[LowStockEntry]:
    moment = now or now_utc()
    cutoff = format_instant(moment - timedelta(days=LOW_STOCK_WINDOW_DAYS))
    entries: list[LowStockEntry] = []
    for material in list_materials(store, status="active"):
        if material.reorder_threshold_mg <= 0:
            continue
        balance = stock_balance_mg(store, material.id)
        if balance > material.reorder_threshold_mg:
            continue
        consumed = _sum(
            store,
            "SELECT COALESCE(-SUM(amount_mg), 0) FROM stock_movements"
            " WHERE material_id = ? AND kind = 'consume' AND created_at >= ?",
            (material.id, cutoff),
        )
        days = round(balance * LOW_STOCK_WINDOW_DAYS / consumed, 1) if consumed > 0 else None
        entries.append(
            LowStockEntry(
                material_id=material.id,
                name=material.name,
                balance_mg=balance,
                reorder_threshold_mg=material.reorder_threshold_mg,
                consumed_90d_mg=consumed,
                days_of_cover=days,
            )
        )
    entries.sort(
        key=lambda entry: (
            entry.days_of_cover is None,
            entry.days_of_cover if entry.days_of_cover is not None else 0.0,
            entry.name.lower(),
        )
    )
    return entries
