"""Shop product record and read queries.

Split from :mod:`kilnkeeper.shop_products` (stock ledger);
``shop_products`` re-exports these names.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from kilnkeeper.money import format_cents
from kilnkeeper.query import get_or_404
from kilnkeeper.store import Store

STATUSES = ("active", "retired")


@dataclass(frozen=True)
class ShopProduct:
    id: int
    sku: str
    name: str
    description: str
    price_cents: int
    material_id: int | None
    material_mg_per_unit: int | None
    status: str

    @property
    def is_material_linked(self) -> bool:
        return self.material_id is not None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "sku": self.sku,
            "name": self.name,
            "description": self.description,
            "price_cents": self.price_cents,
            "price": format_cents(self.price_cents),
            "material_id": self.material_id,
            "material_mg_per_unit": self.material_mg_per_unit,
            "status": self.status,
        }


def _from_row(row: sqlite3.Row) -> ShopProduct:
    return ShopProduct(
        id=int(row["id"]),
        sku=str(row["sku"]),
        name=str(row["name"]),
        description=str(row["description"]),
        price_cents=int(row["price_cents"]),
        material_id=row["material_id"],
        material_mg_per_unit=row["material_mg_per_unit"],
        status=str(row["status"]),
    )


def get_product(store: Store, product_id: int) -> ShopProduct:
    return _from_row(get_or_404(store, "shop product", product_id))


def find_product_by_sku(store: Store, sku: str) -> ShopProduct | None:
    row = store.one("SELECT * FROM shop_products WHERE sku = ?", (sku.strip(),))
    return None if row is None else _from_row(row)
