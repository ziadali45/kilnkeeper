"""Shop products and countable stock.

Countable products keep a derived stock ledger like materials.
Material-linked products (a 10 kg clay bag) derive availability from
the material's milligram stock instead — one ledger per physical
stock, so the low-stock report sees shop draw-down and weighted
average value flows out on sale.
"""

from __future__ import annotations

from kilnkeeper.errors import (
    ConflictError,
    InsufficientStockError,
    ValidationError,
    require_actor,
)
from kilnkeeper.materials import consume_material, get_material, stock_balance_mg
from kilnkeeper.query import ClauseBuilder, page_clause
from kilnkeeper.shop_product_model import STATUSES as STATUSES  # re-export
from kilnkeeper.shop_product_model import ShopProduct as ShopProduct  # re-export
from kilnkeeper.shop_product_model import _from_row
from kilnkeeper.shop_product_model import find_product_by_sku as find_product_by_sku  # re-export
from kilnkeeper.shop_product_model import get_product as get_product  # re-export
from kilnkeeper.stock_adjustments import return_stock
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc


def create_product(
    store: Store,
    *,
    sku: str,
    name: str,
    actor: str,
    price_cents: int = 0,
    description: str = "",
    material_id: int | None = None,
    material_mg_per_unit: int | None = None,
) -> ShopProduct:
    actor = require_actor(actor)
    cleaned_sku = sku.strip()
    cleaned_name = " ".join(name.split())
    if not cleaned_sku:
        raise ValidationError("product sku must not be blank")
    if not cleaned_name:
        raise ValidationError("product name must not be blank")
    if price_cents < 0:
        raise ValidationError("price must not be negative")
    if (material_id is None) != (material_mg_per_unit is None):
        raise ValidationError("material link needs both material and mg per unit")
    if material_mg_per_unit is not None and material_mg_per_unit <= 0:
        raise ValidationError("material mg per unit must be greater than zero")
    stamp = format_instant(now_utc())
    with store.transaction():
        if material_id is not None:
            get_material(store, material_id)
        existing = find_product_by_sku(store, cleaned_sku)
        if existing is not None:
            raise ConflictError(
                f"a product with sku {cleaned_sku!r} already exists",
                details={"product_id": existing.id},
            )
        cursor = store.execute(
            "INSERT INTO shop_products (sku, name, description, price_cents,"
            " material_id, material_mg_per_unit, status, created_by, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                cleaned_sku,
                cleaned_name,
                description.strip(),
                price_cents,
                material_id,
                material_mg_per_unit,
                actor,
                stamp,
                stamp,
            ),
        )
        product_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="shop.product_created",
            entity="shop_product",
            entity_id=product_id,
            detail={"sku": cleaned_sku, "price_cents": price_cents},
        )
        return get_product(store, product_id)


def retire_product(store: Store, product_id: int, *, actor: str) -> ShopProduct:
    actor = require_actor(actor)
    with store.transaction():
        product = get_product(store, product_id)
        if product.status == "retired":
            raise ConflictError(f"product {product_id} is already retired")
        store.execute(
            "UPDATE shop_products SET status = 'retired', updated_at = ? WHERE id = ?",
            (format_instant(now_utc()), product_id),
        )
        store.audit(
            actor=actor,
            action="shop.product_retired",
            entity="shop_product",
            entity_id=product_id,
            detail={"sku": product.sku},
        )
        return get_product(store, product_id)


def list_products(
    store: Store,
    *,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[ShopProduct]:
    builder = ClauseBuilder().choice("status", status, STATUSES)
    page, page_params = page_clause(limit, offset)
    sql = f"SELECT * FROM shop_products{builder.where()} ORDER BY sku, id{page}"
    rows = store.all(sql, [*builder.params, *page_params])
    return [_from_row(row) for row in rows]


def product_stock(store: Store, product: ShopProduct) -> int:
    """Units available. Material-linked products floor-divide the
    material's milligram stock; the remainder stays as loose material."""
    if product.material_id is not None and product.material_mg_per_unit is not None:
        balance = stock_balance_mg(store, product.material_id)
        return max(balance, 0) // product.material_mg_per_unit
    row = store.one(
        "SELECT COALESCE(SUM(quantity), 0) AS units FROM shop_stock_movements WHERE product_id = ?",
        (product.id,),
    )
    assert row is not None
    return int(row["units"])


def receive_stock(
    store: Store, product_id: int, quantity: int, *, actor: str, note: str = ""
) -> int:
    actor = require_actor(actor)
    if quantity <= 0:
        raise ValidationError("receive quantity must be greater than zero")
    with store.transaction():
        product = get_product(store, product_id)
        if product.is_material_linked:
            raise ConflictError(
                "material-linked products receive stock as material, not units",
                details={"product_id": product_id, "material_id": product.material_id},
            )
        _record_movement(store, product, "receive", quantity, actor, note=note)
        return product_stock(store, product)


def adjust_stock(
    store: Store,
    product_id: int,
    quantity_delta: int,
    *,
    actor: str,
    reason: str,
    waste: bool = False,
) -> int:
    """Signed correction (or waste write-off) with a mandatory reason;
    stock may never go negative through an adjustment."""
    actor = require_actor(actor)
    if quantity_delta == 0:
        raise ValidationError("adjustment must not be zero")
    if not reason.strip():
        raise ValidationError("a stock adjustment needs a reason")
    with store.transaction():
        product = get_product(store, product_id)
        if product.is_material_linked:
            raise ConflictError(
                "material-linked products adjust stock as material, not units",
                details={"product_id": product_id, "material_id": product.material_id},
            )
        available = product_stock(store, product)
        if available + quantity_delta < 0:
            raise InsufficientStockError(
                f"only {available} units of {product.sku} on hand",
                details={"product_id": product_id, "available": available},
            )
        _record_movement(
            store,
            product,
            "waste" if waste else "adjust",
            quantity_delta,
            actor,
            note=reason.strip(),
        )
        return product_stock(store, product)


def consume_stock(
    store: Store,
    product: ShopProduct,
    quantity: int,
    *,
    actor: str,
    source_type: str,
    source_id: int,
) -> None:
    """Draw units for a sale item. Caller owns the transaction; the
    sourced movement makes a repeated draw for the same item a
    constraint violation rather than a double decrement."""
    if quantity <= 0:
        raise ValidationError("consume quantity must be greater than zero")
    available = product_stock(store, product)
    if available < quantity:
        raise InsufficientStockError(
            f"only {available} units of {product.sku} on hand",
            details={
                "product_id": product.id,
                "sku": product.sku,
                "available": available,
                "requested": quantity,
            },
        )
    if product.is_material_linked:
        assert product.material_id is not None
        assert product.material_mg_per_unit is not None

        consume_material(
            store,
            product.material_id,
            amount_mg=product.material_mg_per_unit * quantity,
            actor=actor,
            note=f"shop sale of {quantity} x {product.sku}",
            source_type=source_type,
            source_id=source_id,
        )
        return
    _record_movement(
        store,
        product,
        "sale",
        -quantity,
        actor,
        source_type=source_type,
        source_id=source_id,
    )


def restock(
    store: Store,
    product: ShopProduct,
    quantity: int,
    *,
    actor: str,
    source_type: str,
    source_id: int,
) -> None:
    """Put units back for a return/void. Material-linked restock goes
    through ``return_stock``: capped at prior consumption, value back
    at the average cost of what was consumed."""
    if quantity <= 0:
        raise ValidationError("restock quantity must be greater than zero")
    if product.is_material_linked:
        assert product.material_id is not None
        assert product.material_mg_per_unit is not None

        return_stock(
            store,
            product.material_id,
            amount_mg=product.material_mg_per_unit * quantity,
            note=f"shop return of {quantity} x {product.sku}",
            actor=actor,
        )
        return
    _record_movement(
        store,
        product,
        "return",
        quantity,
        actor,
        source_type=source_type,
        source_id=source_id,
    )


def _record_movement(
    store: Store,
    product: ShopProduct,
    kind: str,
    quantity: int,
    actor: str,
    *,
    note: str = "",
    source_type: str | None = None,
    source_id: int | None = None,
) -> None:
    store.execute(
        "INSERT INTO shop_stock_movements (product_id, kind, quantity,"
        " source_type, source_id, note, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            product.id,
            kind,
            quantity,
            source_type,
            source_id,
            note,
            actor,
            format_instant(now_utc()),
        ),
    )
    store.audit(
        actor=actor,
        action=f"shop.stock_{kind}",
        entity="shop_product",
        entity_id=product.id,
        detail={"sku": product.sku, "quantity": quantity},
    )
