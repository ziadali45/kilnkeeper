from __future__ import annotations

import pytest

from kilnkeeper.errors import ConflictError, InsufficientStockError, ValidationError
from kilnkeeper.materials import create_material, record_purchase
from kilnkeeper.members import create_member
from kilnkeeper.pieces import create_piece, transition_piece
from kilnkeeper.shop_listings import list_listings, list_piece, withdraw_listing
from kilnkeeper.shop_products import (
    adjust_stock,
    create_product,
    find_product_by_sku,
    product_stock,
    receive_stock,
    retire_product,
)
from kilnkeeper.store import Store

ACTOR = "desk"


def test_product_stock_ledger(memory_store: Store) -> None:
    product = create_product(
        memory_store, sku="TOOL-1", name="Rib tool", actor=ACTOR, price_cents=850
    )
    assert product_stock(memory_store, product) == 0
    assert receive_stock(memory_store, product.id, 10, actor=ACTOR) == 10
    assert adjust_stock(memory_store, product.id, -2, actor=ACTOR, reason="display") == 8
    assert adjust_stock(memory_store, product.id, -1, actor=ACTOR, reason="broken", waste=True) == 7
    with pytest.raises(InsufficientStockError):
        adjust_stock(memory_store, product.id, -99, actor=ACTOR, reason="oops")
    with pytest.raises(ValidationError):
        adjust_stock(memory_store, product.id, -1, actor=ACTOR, reason=" ")
    with pytest.raises(ConflictError):
        create_product(memory_store, sku="TOOL-1", name="Again", actor=ACTOR)
    assert find_product_by_sku(memory_store, "TOOL-1") is not None
    retire_product(memory_store, product.id, actor=ACTOR)
    with pytest.raises(ConflictError):
        retire_product(memory_store, product.id, actor=ACTOR)


def test_material_linked_product_stock(memory_store: Store) -> None:
    clay = create_material(memory_store, name="Stoneware", actor=ACTOR)
    record_purchase(memory_store, clay.id, amount_mg=25_500_000, total_cost_cents=5100, actor=ACTOR)
    bag = create_product(
        memory_store,
        sku="CLAY-10",
        name="Stoneware 10 kg bag",
        actor=ACTOR,
        price_cents=3200,
        material_id=clay.id,
        material_mg_per_unit=10_000_000,
    )
    # 25.5 kg on hand sells as two whole bags; the rest stays loose.
    assert product_stock(memory_store, bag) == 2
    with pytest.raises(ConflictError):
        receive_stock(memory_store, bag.id, 5, actor=ACTOR)
    with pytest.raises(ValidationError):
        create_product(memory_store, sku="BAD", name="Bad", actor=ACTOR, material_id=clay.id)


def _ready_piece(memory_store: Store) -> int:
    member = create_member(memory_store, name="Ada", email="ada@example.org", actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=member.id,
        title="Vase",
        clay_body="stoneware",
        weight_grams=800,
        actor=ACTOR,
        initial_state="ready",
    )
    return piece.id


def test_listing_lifecycle(memory_store: Store) -> None:
    piece_id = _ready_piece(memory_store)
    listing = list_piece(
        memory_store, piece_id, price_cents=4500, commission_percent=30, actor=ACTOR
    )
    assert listing.status == "listed"
    with pytest.raises(ConflictError):
        list_piece(memory_store, piece_id, price_cents=4500, actor=ACTOR)
    withdrawn = withdraw_listing(memory_store, listing.id, actor=ACTOR)
    assert withdrawn.status == "withdrawn"
    relisted = list_piece(memory_store, piece_id, price_cents=4000, actor=ACTOR)
    assert relisted.price_cents == 4000
    assert len(list_listings(memory_store, status="listed")) == 1
    # The desk cannot mark a piece sold by hand.
    with pytest.raises(ConflictError):
        transition_piece(memory_store, piece_id, "sold", actor=ACTOR)


def test_listing_requires_ready_piece(memory_store: Store) -> None:
    member = create_member(memory_store, name="Bob", email="bob@example.org", actor=ACTOR)
    piece = create_piece(
        memory_store,
        member_id=member.id,
        title="Wet bowl",
        clay_body="earthenware",
        weight_grams=400,
        actor=ACTOR,
    )
    with pytest.raises(ConflictError):
        list_piece(memory_store, piece.id, price_cents=1000, actor=ACTOR)


def test_material_linked_sale_and_return(memory_store: Store) -> None:
    from kilnkeeper.materials import stock_balance_mg
    from kilnkeeper.shop_returns import return_item
    from kilnkeeper.shop_sales import create_sale

    clay = create_material(memory_store, name="Stoneware", actor=ACTOR)
    record_purchase(memory_store, clay.id, amount_mg=25_000_000, total_cost_cents=5000, actor=ACTOR)
    bag = create_product(
        memory_store,
        sku="CLAY-10",
        name="Stoneware 10 kg bag",
        actor=ACTOR,
        price_cents=3200,
        material_id=clay.id,
        material_mg_per_unit=10_000_000,
    )
    sale = create_sale(
        memory_store, actor=ACTOR, product_items=[(bag.id, 2)], payment_method="cash"
    )
    assert stock_balance_mg(memory_store, clay.id) == 5_000_000
    assert product_stock(memory_store, bag) == 0
    return_item(memory_store, sale.id, sale.items[0].id, 1, actor=ACTOR, refund_method="cash")
    assert stock_balance_mg(memory_store, clay.id) == 15_000_000
    assert product_stock(memory_store, bag) == 1


def test_product_validation(memory_store: Store) -> None:
    with pytest.raises(ValidationError):
        create_product(memory_store, sku=" ", name="X", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_product(memory_store, sku="X", name=" ", actor=ACTOR)
    with pytest.raises(ValidationError):
        create_product(memory_store, sku="X", name="X", actor=ACTOR, price_cents=-1)
    product = create_product(memory_store, sku="X", name="X", actor=ACTOR)
    with pytest.raises(ValidationError):
        receive_stock(memory_store, product.id, 0, actor=ACTOR)
    with pytest.raises(ValidationError):
        adjust_stock(memory_store, product.id, 0, actor=ACTOR, reason="none")
